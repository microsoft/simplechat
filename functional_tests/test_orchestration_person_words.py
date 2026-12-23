#!/usr/bin/env python3
# test_orchestration_person_words.py
"""
Functional test for the addresses an email or invite that nobody reviews may go to.
Version: 1.0.268
Implemented in: 1.0.268

This test ensures, through the real planner loop on a scrubbed turn of run 25, that where an item
goes out without a review card (auto_send and draft_delayed) an address the plan states as given by
the request stands only when the person wrote it; that one they did not write is told to the
planner once and then asked for, or left out and said in the reply; that no such plan ends the
turn; and that where the person sees the card the plan stands as before. The model is the only stub.
"""

import os
import sys

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(TESTS_DIR)

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)
from test_orchestration_person_fields import (  # noqa: E402
    EVERY_ASK, entries_of, fields, offered, plan_for, plan_turn, stated,
)
from functions_orchestration_context import typed_by_person  # noqa: E402

AUTOMATIC = ("auto_send", "draft_delayed")
ANN, BOB = "ann@example.test", "bob@example.test"
REQUEST = f"Email the summary to {ANN}."


def mail(*entries):
    return plan_for("TRE-15", {**EVERY_ASK, "mail": list(entries)})


def to(*addresses):
    return stated("send_mail", "to_recipients", "request", value=list(addresses))


def cc(*addresses):
    return stated("send_mail", "cc_recipients", "request", value=list(addresses))


def settled(plan, step_id="mail"):
    return [(entry["field"], entry["origin"], entry.get("value")) for entry in entries_of(plan, step_id)]


def turn(user_text, assistant_text="Noted."):
    """The earlier turn as the planner is shown it, and the reader of the person's side of it."""
    return {
        "conversation": {"recent_turns": [
            {"id": "user-1", "role": "user", "content": user_text},
            {"id": "assistant-1", "role": "assistant", "content": assistant_text},
        ]},
    }


# --- the whole address, compared without case ----------------------------------------------------

@pytest.mark.parametrize("text", [
    "ann@x.com", "Send it to ann@x.com.", "ANN@X.com, please", "Ann <Ann@x.com>", "(ann@x.com)", "to:ann@x.com;bob@x.com",
    "'ann@x.com'", "**ann@x.com**", "`ann@x.com`", "Is it ann@x.com?\nYes", "joann@x.com and ann@x.com",
])
def test_an_address_that_stands_whole_is_found(text):
    assert fields.stands_in("ann@x.com", text) is True


@pytest.mark.parametrize("text", [
    "joann@x.com", "jo.ann@x.com", "jo-ann@x.com", "jo_ann@x.com", "jo+ann@x.com", "o'ann@x.com", "éann@x.com",
    "ann@x.com.au", "ann@x.community", "ann@x.com-corp.test", "ann@x.comé", "ann@x.com… (excerpt)",
    "a\\nann@x.com", "ann at x.com", "Ann, x.com", "ann@x.co", "", None,
])
def test_a_part_of_a_longer_address_is_not(text):
    assert fields.stands_in("ann@x.com", text) is False


def test_the_earlier_messages_are_read_only_when_nothing_else_gives_the_address_and_once():
    reads = []
    words = fields.PersonWords([REQUEST], read_earlier=lambda: reads.append(1) or [f"Copy {BOB}"])
    assert words.give(ANN) is True and reads == []
    found, again, other = words.give(BOB), words.give(BOB), words.give("eve@example.test")
    assert (found, again, other) == (True, True, False) and reads == [1]


# --- the plan rule, in both automatic modes --------------------------------------------------------

@pytest.mark.parametrize("mode", AUTOMATIC)
@pytest.mark.parametrize("stated_address, context", [
    # Read in a document, which the planner is shown beside the request.
    (BOB, {"candidate_documents": [{"document_id": "d1", "title": f"Contact {BOB}"}]}),
    # Made up: it is nowhere.
    ("made.up@example.test", {}),
    # Said only by the assistant, and remembered only by the memory.
    (BOB, turn("Who runs the review?", f"Bob does, at {BOB}.")),
    (BOB, {"memory": {"messages": [{"content": f"Bob is {BOB}."}]}}),
    # Only in the resolver's rewriting of the request.
    (BOB, {"message": f"Email the summary to {BOB}.", "request_resolution": {"resolved_message": f"Email {BOB}."}}),
    # Part of a longer address the person did write, on either side.
    (ANN, {"original_message": f"Email jo{ANN}."}),
    (ANN, {"original_message": f"Email {ANN}.au"}),
])
def test_an_address_the_person_did_not_write_is_told_once_and_then_asked_for(
    harness, mode, stated_address, context,  # noqa: F811
):
    plan = mail(to(stated_address))
    context = {
        "original_message": "Email the summary.",
        "person_words": {"read_messages": lambda ids: ["Who runs the review?"] if ids == ["user-1"] else []}, **context,
    }
    kind, accepted, told, stood = plan_turn(harness, [plan, plan], mode=mode, **context)
    assert kind == "plan" and len(told) == 1
    assert fields.RULE_NOT_WRITTEN in told[0] and stated_address in told[0]
    assert stood == [fields.RULE_NOT_WRITTEN]
    assert settled(accepted) == [("to_recipients", "ask", None)]


@pytest.mark.parametrize("mode", AUTOMATIC)
@pytest.mark.parametrize("stated_value, context", [
    ([ANN], {"original_message": REQUEST}),
    ([ANN], {"original_message": f"Email {ANN.upper()}."}),
    ([ANN], {**turn(f"My reviewer is {ANN}."), "original_message": "Email them the summary."}),
    (["self"], {"original_message": "Email me the summary."}),
    ([ANN], {"original_message": "Email my reviewer.", "clarifications": [
        {"question": "Who is it?", "action": "accept", "answer": {"who": f"Ann, {ANN}"}},
    ]}),
    ([ANN], {"original_message": "Email my reviewer.", "person_words": {"texts": [f"Send it to {ANN}."]}}),
    ([ANN], {"original_message": "Email my reviewer.", "person_words": {"addresses": [ANN]}}),
])
def test_an_address_the_person_wrote_stands_at_once(harness, mode, stated_value, context):  # noqa: F811
    words = {"read_messages": lambda ids: [f"My reviewer is {ANN}."] if ids == ["user-1"] else []}
    context = {**context, "person_words": {**words, **context.get("person_words", {})}}
    kind, accepted, told, _stood = plan_turn(
        harness, [mail(stated("send_mail", "to_recipients", "request", value=stated_value))], mode=mode, **context,
    )
    assert kind == "plan" and told == []
    assert settled(accepted) == [("to_recipients", "request", stated_value)]


@pytest.mark.parametrize("mode", AUTOMATIC)
def test_what_a_workflow_saved_is_its_request_and_the_text_the_server_added_is_not(harness, mode):  # noqa: F811
    context = {
        "original_message": f"{REQUEST}\n\n[Previous workflow task output]\nAlso tell {BOB}.",
        "person_words": {"request": REQUEST},
    }
    plan = mail(to(ANN), cc(BOB))
    kind, accepted, told, _stood = plan_turn(harness, [plan, plan], mode=mode, **context)
    assert kind == "plan" and len(told) == 1 and BOB in told[0]
    assert settled(accepted) == [("to_recipients", "request", [ANN]), ("cc_recipients", "left_out", [BOB])]


@pytest.mark.parametrize("mode", AUTOMATIC)
@pytest.mark.parametrize("second", ["states it again", "leaves it out itself"])
@pytest.mark.parametrize("field", ["cc_recipients", "bcc_recipients"])
def test_a_copied_person_nobody_gave_is_left_out_and_said(harness, mode, second, field):  # noqa: F811
    """Once told, the planner may drop the person itself. The reply says it all the same."""
    copied = stated("send_mail", field, "request", value=[ANN, BOB])
    again = mail(to(ANN), copied) if second == "states it again" else mail(to(ANN))
    kind, accepted, told, _stood = plan_turn(
        harness, [mail(to(ANN), copied), again], mode=mode, original_message=REQUEST,
    )
    assert kind == "plan" and len(told) == 1
    left = [entry for entry in entries_of(accepted, "mail") if entry["origin"] == "left_out"]
    assert [(entry["field"], entry["value"]) for entry in left] == [(field, [BOB])]
    kept = [entry["value"] for entry in entries_of(accepted, "mail") if entry["field"] == field and entry not in left]
    assert kept == ([[ANN]] if second == "states it again" else [])
    note = fields.left_out_note(accepted, [{"step_id": "mail", "status": "completed"}])
    assert note.startswith("Left out of an email or invite:") and note.count(BOB) == 1 and ANN not in note


@pytest.mark.parametrize("mode", AUTOMATIC)
def test_an_attendee_nobody_gave_is_left_out_of_the_invite(harness, mode):  # noqa: F811
    entries = [*EVERY_ASK["meeting"], stated("create_calendar_invite", "attendee_emails", "request", value=[BOB])]
    plan = plan_for("TRE-15", {**EVERY_ASK, "meeting": entries})
    kind, accepted, _told, _stood = plan_turn(harness, [plan, plan], mode=mode, original_message="Set up a review.")
    assert kind == "plan"
    assert settled(accepted, "meeting")[-1] == ("attendee_emails", "left_out", [BOB])
    assert "is not invited" in fields.left_out_note(accepted, [{"step_id": "meeting", "status": "failed"}])
    assert fields.left_out_note(accepted, [{"step_id": "meeting", "status": "skipped"}]) == ""


def test_a_recipient_dropped_beside_one_who_stands_is_said_too(harness):  # noqa: F811
    kind, accepted, _told, _stood = plan_turn(
        harness, [mail(to(ANN, BOB)), mail(to(ANN))], mode="auto_send", original_message=REQUEST,
    )
    assert kind == "plan"
    assert settled(accepted) == [("to_recipients", "request", [ANN]), ("to_recipients", "left_out", [BOB])]


def test_a_person_left_out_before_is_used_once_the_person_gives_the_address(harness):  # noqa: F811
    """A changed plan may copy what the server wrote in the plan it changes."""
    copied = mail(to(ANN), stated("send_mail", "cc_recipients", "left_out", value=[BOB]))
    told_before = [{"step": "mail", "function": "send_mail", "item": 1, "field": "cc_recipients", "people": [BOB]}]
    kind, accepted, told, _stood = plan_turn(
        harness, [copied], mode="auto_send", original_message=REQUEST,
        person_words={"texts": [f"Copy {BOB} on it."], "left_out": told_before},
    )
    assert kind == "plan" and told == []
    assert settled(accepted) == [("to_recipients", "request", [ANN]), ("cc_recipients", "request", [BOB])]


def test_a_changed_plan_that_drops_a_person_left_out_before_still_says_so(harness):  # noqa: F811
    told_before = [{"step": "mail", "function": "send_mail", "item": 1, "field": "cc_recipients", "people": [BOB]}]
    kind, accepted, _told, _stood = plan_turn(
        harness, [mail(to(ANN))], mode="auto_send", original_message=REQUEST, person_words={"left_out": told_before},
    )
    assert kind == "plan" and settled(accepted)[-1] == ("cc_recipients", "left_out", [BOB])


def test_a_left_out_entry_does_not_stand_for_the_recipient(harness):  # noqa: F811
    plan = mail(stated("send_mail", "to_recipients", "left_out", value=[BOB]))
    kind, accepted, told, _stood = plan_turn(harness, [plan, plan], mode="auto_send", original_message=REQUEST)
    assert kind == "plan" and "needed_fields_missing" in told[0]
    assert ("to_recipients", "ask", None) in settled(accepted)


# --- where the person sees the card ----------------------------------------------------------------

@pytest.mark.parametrize("address, written", [(ANN, True), ("made.up@example.test", False), (BOB, False)])
def test_a_reviewed_item_keeps_the_address_its_plan_states(harness, address, written):  # noqa: F811
    kind, accepted, told, _stood = plan_turn(
        harness, [mail(to(address), cc(address))], mode="draft_manual", original_message=REQUEST,
        **turn("Who runs the review?", f"Bob does, at {BOB}."),
    )
    assert kind == "plan" and told == []
    assert settled(accepted) == [("to_recipients", "request", [address]), ("cc_recipients", "request", [address])]
    assert [fields.REVIEWED_ONLY in entry for entry in entries_of(accepted, "mail")] == [not written] * 2
    # Only what was held to the person's words is given to a plan made from this one.
    assert fields.given_addresses(accepted) == ([address] * 2 if written else [])


def test_the_planner_cannot_say_itself_that_an_entry_needs_no_review(harness):  # noqa: F811
    entry = {**to(BOB), fields.REVIEWED_ONLY: False}
    _kind, accepted, _told, _stood = plan_turn(harness, [mail(entry)], mode="draft_manual", original_message=REQUEST)
    assert entries_of(accepted, "mail")[0][fields.REVIEWED_ONLY] is True


@pytest.mark.parametrize("mode, reason", [("draft_manual", None), ("auto_send", fields.NOT_WRITTEN), (None, fields.NOT_WRITTEN)])
def test_an_address_planned_for_a_card_is_not_used_once_the_action_shows_none(mode, reason):
    """The delivery mode is the action's, and may change between the plan and its run."""
    plan = mail(to(BOB))
    plan["steps"] = [{**step, "depends_on": []} for step in plan["steps"]]
    fields.settle_person_fields(plan, offered(mode="draft_manual"), words=fields.PersonWords([REQUEST]))
    step = next(step for step in plan["steps"] if step["step_id"] == "mail")
    gate = fields.PersonFieldGate(fields.gate_items(step, {}), modes={"send_mail": mode})
    refusal = gate.check("send_mail", {"to_recipients": [BOB]})
    assert (refusal or {}).get("reason") == reason
    assert [entry["reason"] for entry in gate.not_made()] == ([reason] if reason else [])


# --- whose message it is -------------------------------------------------------------------------

@pytest.mark.parametrize("metadata, typed", [
    ({}, True), ({"user_info": {"user_id": "owner"}}, True), ({"orchestration": {"turn_id": "t1"}}, True),
    ({"user_info": {"user_id": "someone-else"}}, False), ({"source": "workflow", "workflow": {"run_id": "r"}}, False),
    ({"workflow_id": "w", "workflow_run_id": "r"}, False), ({"conversation_handoff": {"id": "h"}}, False),
    ({"user_info": {"user_id": "owner"}, "posted_via": "agent_action"}, False),
])
def test_a_message_the_application_saved_as_the_user_is_not_the_persons_own(metadata, typed):
    assert typed_by_person({"role": "user", "content": ANN, "metadata": metadata}, "owner") is typed
    assert typed_by_person({"role": "assistant", "content": ANN, "metadata": metadata}, "owner") is False


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
