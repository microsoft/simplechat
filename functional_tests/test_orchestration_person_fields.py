#!/usr/bin/env python3
# test_orchestration_person_fields.py
"""
Functional test for the fields of an email or invite that only a person gives, as a plan states them.
Version: 1.0.325
Implemented in: 1.0.268

This test ensures, through the real planner loop on the scrubbed turns of TRE-15 and OIG-10 in
run 25 (run25_person_fields.json), that the planner is told which fields a person gives; that a
plan which names an email or an invite and does not say where its fields come from is returned
with every one of them; that a plan which states ``ask`` is accepted; that no answer of the
planner ends the turn, whatever it states; and that the values, forms and notes built from the
statement are exact. Also, from 1.0.325, that an invite to others which goes out by itself has
its times confirmed in the form, filled in with what the plan read; and that a local agent's
operate step states the emails and invites it makes, held as ones nobody sees first. The model is
the only stub.
"""

import importlib
import json
import os
import sys

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(TESTS_DIR)

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)

import functions_action_catalog as catalog  # noqa: E402
import functions_orchestration_person_fields as fields  # noqa: E402
from functions_orchestration_turn_ledger import TurnLedger  # noqa: E402

with open(os.path.join(TESTS_DIR, "run25_person_fields.json"), encoding="utf-8") as handle:
    CASES = json.load(handle)["cases"]

PERSON = "reader@example.test"
MAIL, CALENDAR = "action:v1:global:mail", "action:v1:global:calendar"


def offered(case="TRE-15", mode=None):
    """The turn's actions as the catalog holds them."""
    return [{
        "action_ref": action["action_ref"], "id": action["type"], "name": action["type"], "type": action["type"],
        "display_name": action["type"], "description": "Microsoft 365.", "scope_label": "Global",
        "operation_capabilities": [{
            "function_name": action["function"], "description": action["function"], "execution_intent": "operate",
            "delivery_mode": mode or action["delivery_mode"],
        }, {"function_name": "search_users", "description": "Find people.", "execution_intent": "gather"}],
    } for action in CASES[case]["actions"]]


def stated(function, field, origin="ask", **extra):
    return {"function": function, "field": field, "origin": origin, **extra}


EVERY_ASK = {
    "mail": [stated("send_mail", "to_recipients")],
    "meeting": [stated("create_calendar_invite", name) for name in ("start_datetime", "end_datetime")],
}


def plan_for(case, entries=None):
    """The saved turn's text step, with the two operation steps its request asked for."""
    draft = CASES[case]["saved_step"]["step_id"]

    def operation(step_id, action_ref):
        step = {
            "step_id": step_id, "capability_id": "action_invoke", "title": step_id.capitalize(),
            "arguments": {"action_ref": action_ref, "task": "Prepare it for approval.", "execution_intent": "operate"},
            "inputs": {"content": {"binding": {
                "version": "orchestration-input-binding-v1", "step_id": draft, "output_name": "answer",
                "existing_result": None,
            }, "allow_partial": False}},
        }
        if entries is not None and step_id in entries:
            step["person_fields"] = entries[step_id]
        return step

    return {
        "kind": "plan", "intent": {"summary": "Drafts.", "complexity": "simple"}, "assumptions": [],
        "steps": [{
            "step_id": draft, "capability_id": "compose", "title": "Write the drafts",
            "arguments": {"instruction": "Write both.", "knowledge_basis": "sources_and_general_knowledge"},
            "inputs": {}, "outputs": [{"name": "answer", "kind": "markdown-v1"}],
        }, operation("mail", MAIL), operation("meeting", CALENDAR), {
            "step_id": "reply", "capability_id": "compose", "title": "Write the reply",
            "arguments": {"instruction": "Say what was prepared.", "knowledge_basis": "sources"},
            "inputs": {name: {"binding": {
                "version": "orchestration-input-binding-v1", "step_id": name, "output_name": "prepared",
                "existing_result": None,
            }, "allow_partial": True} for name in ("mail", "meeting")},
            "outputs": [{"name": "answer", "kind": "markdown-v1"}],
        }],
        "final_response": {
            "version": "orchestration-input-binding-v1", "step_id": "reply", "output_name": "answer",
            "existing_result": None,
        },
    }


def plan_turn(harness, replies, *, case="TRE-15", mode=None, **context):  # noqa: F811
    """One planning exchange over the saved turn; returns its result, what it was told and the ledger."""
    harness.settings.update({"enable_semantic_kernel": True, "enable_chat_orchestration_actions": True})
    harness.replies = [json.dumps(reply) for reply in replies]
    ledger = TurnLedger()
    kind, plan = harness.planner.plan_request(
        CASES[case]["request"], {
            # As build_planner_context gives them to the planner.
            "actions": catalog.build_action_planner_projection(offered(case, mode)), "request_resolution": {"relationship": "new_topic"}, **context,
        }, "conversation-1", "owner", settings=harness.settings, seeds={}, contract_version=2,
        request_context={**harness.services().capability_request_bindings(), "action_catalog": offered(case, mode)},
        existing_results={},
        ledger=ledger, export_catalog=harness.services().export_catalog(),
        composition_profiles=harness.service_bindings.composition_profiles(),
    )
    told = [call["messages"][-1]["content"] for call in harness.model_calls[1:]]
    stood = [entry["code"] for entry in ledger.entries(kind="observation") if entry.get("outcome") == "stands"]
    return kind, plan, told, stood


def entries_of(plan, step_id):
    return next(step for step in plan["steps"] if step["step_id"] == step_id).get("person_fields")


# --- the two saved turns ----------------------------------------------------------------------

@pytest.mark.parametrize("case", sorted(CASES))
def test_a_plan_that_names_an_item_and_not_its_fields_is_told_all_of_them_at_once(harness, case):  # noqa: F811
    kind, plan, told, stood = plan_turn(harness, [plan_for(case), plan_for(case, EVERY_ASK)], case=case)
    assert kind == "plan" and len(told) == 1 and stood == []
    assert fields.RULE_NOT_ACCOUNTED in told[0]
    assert "send_mail" in told[0] and "create_calendar_invite" in told[0]
    # The planner was given the fields with the functions, and how to state them.
    first = json.dumps(harness.model_calls[0]["messages"])
    assert "to_recipients" in first and "start_datetime" in first and "Fields only a person gives" in first
    assert fields.states_person_fields(plan)
    assert [entry["origin"] for entry in entries_of(plan, "mail")] == ["ask"]
    assert [entry["field"] for entry in entries_of(plan, "meeting")] == ["start_datetime", "end_datetime"]


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_plan_that_states_ask_is_accepted_at_once(harness, case):  # noqa: F811
    kind, plan, told, _stood = plan_turn(harness, [plan_for(case, EVERY_ASK)], case=case)
    assert kind == "plan" and told == []
    assert fields.makes_only_asked(plan["steps"][1]) and fields.makes_only_asked(plan["steps"][2])


# --- nothing ends the turn ---------------------------------------------------------------------

UNUSABLE = {
    "nothing stated": None,
    "an answer nobody gave": {**EVERY_ASK, "mail": [stated("send_mail", "to_recipients", "answer", value=[PERSON])]},
    "a source the step does not read": {
        **EVERY_ASK, "mail": [stated("send_mail", "to_recipients", "found", source="owners")],
    },
    "a value that is no address": {
        **EVERY_ASK, "mail": [stated("send_mail", "to_recipients", "request", value="the review team")],
    },
    "not a list": {**EVERY_ASK, "mail": {"to": PERSON}},
}


@pytest.mark.parametrize("name", sorted(UNUSABLE))
def test_a_planner_that_never_states_it_usably_still_has_its_plan(harness, name):  # noqa: F811
    """The field is then asked for: an invented or unusable value never reaches the step."""
    plan = plan_for("TRE-15", UNUSABLE[name])
    kind, accepted, told, stood = plan_turn(harness, [plan, plan])
    assert kind == "plan" and len(told) == 1 and stood
    entries = entries_of(accepted, "mail")
    if name in ("nothing stated", "not a list"):
        # The step named no item: what it then tries to make is held at the call.
        assert entries == []
    else:
        assert entries == [{"function": "send_mail", "field": "to_recipients", "origin": "ask", "item": 1}]


def test_a_person_already_asked_in_this_turn_is_not_asked_again(harness):  # noqa: F811
    given = {"answers": [], "not_given": [{
        "function": "send_mail", "field": "to_recipients", "item": 1, "reason": fields.NOT_GIVEN,
    }]}
    plan = plan_for("TRE-15", EVERY_ASK)
    kind, _plan, told, stood = plan_turn(harness, [plan, plan], person_field_answers=given)
    assert kind == "plan" and fields.RULE_ALREADY_ASKED in told[0]
    assert fields.RULE_ALREADY_ASKED in stood


# --- one answer, one item -------------------------------------------------------------------------

BOB, CAROL = "bob@example.test", "carol@example.test"
BOBS_ANSWER = {"answers": [
    {"function": "send_mail", "field": "to_recipients", "item": 1, "subject": "For Bob", "value": [BOB]},
], "not_given": [
    {"function": "send_mail", "field": "to_recipients", "item": 2, "subject": "For Carol", "reason": fields.NOT_GIVEN},
]}


def email(subject, origin="answer", item=1, **extra):
    return stated("send_mail", "to_recipients", origin, item=item, **({"subject": subject} if subject else {}), **extra)


def two_steps(first, second):
    """The saved turn's plan with its two operation steps both sending mail."""
    plan = plan_for("TRE-15", {"mail": first, "meeting": second})
    next(step for step in plan["steps"] if step["step_id"] == "meeting")["arguments"]["action_ref"] = MAIL
    return plan


LAYOUTS = {
    "same numbers": lambda **extra: plan_for("TRE-15", {
        "mail": [email("For Bob"), email("For Carol", item=2, **extra)], "meeting": []}),
    "swapped numbers": lambda **extra: plan_for("TRE-15", {
        "mail": [email("For Carol", **extra), email("For Bob", item=2)], "meeting": []}),
    "two steps": lambda **extra: two_steps([email("For Carol", **extra)], [email("For Bob")]),
}


def recipients_of(plan):
    return {
        entry["subject"]: (entry["origin"], entry.get("value"))
        for step in plan["steps"] for entry in step.get("person_fields") or ()
    }


@pytest.mark.parametrize("extra", [{}, {"value": [BOB]}], ids=["no value", "the other email's value"])
@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_a_replanned_turn_keeps_each_answer_with_its_own_email(harness, layout, extra):  # noqa: F811
    """1.0.268 gave the second email the first one's address, whatever its number was."""
    plan = LAYOUTS[layout](**extra)
    kind, accepted, told, stood = plan_turn(harness, [plan, plan], person_field_answers=BOBS_ANSWER)
    assert kind == "plan" and fields.RULE_NOT_ANSWERED in told[0] and "no_such_answer_for_this_item" in told[0]
    assert fields.RULE_NOT_ANSWERED in stood
    assert recipients_of(accepted) == {"For Bob": ("answer", [BOB]), "For Carol": ("ask", None)}


@pytest.mark.parametrize("extra", [{}, {"value": [BOB]}], ids=["no value", "the answered value"])
@pytest.mark.parametrize("swapped", [False, True])
def test_a_replanned_turn_fills_in_nothing_where_two_steps_share_the_answered_subject(harness, swapped, extra):  # noqa: F811
    """The answer was for one step's "Update". A new plan cannot say which of the two that was."""
    given = {key: [{**entry, "subject": "Update"} for entry in entries] for key, entries in BOBS_ANSWER.items()}
    steps = [[email("Update", **extra)], [email("Update", "ask")]]
    plan = two_steps(*(reversed(steps) if swapped else steps))
    kind, accepted, told, stood = plan_turn(harness, [plan, plan], person_field_answers=given)
    assert kind == "plan" and "no_such_answer_for_this_item" in told[0] and "subject_shared" in told[0]
    assert len(told) == 1 and stood, "every finding goes back at once, and only once"
    for step_id in ("mail", "meeting"):
        assert [(entry["origin"], entry.get("value")) for entry in entries_of(accepted, step_id)] == [("ask", None)]


AUTOMATIC = ("auto_send", "draft_delayed")


def answered_record(at_call=False, given=True):
    """A run whose form asked for both recipients and was given Bob's, as the run keeps it."""
    def point(number, subject):
        return {
            "key": f"earlier:send_mail:{number}:to_recipients", "step_id": "mail", "function": "send_mail",
            "item": number, "field": "to_recipients", "type": "people", "subject": subject,
            **({"reason": fields.POINT_VALUE_REQUIRED} if at_call else {}),
        }
    points = [point(1, "For Bob"), point(2, "For Carol")]
    return {"step_field_requests": [{
        "request_id": "input_1", "run_id": "run-1", "step_id": "mail", "outcome": "answered", "raised": True,
        **({"at_call": True} if at_call else {}), "points": points, "expires_at": 0,
        "values": {points[0]["key"]: [BOB]} if given else {},
    }]}


def relabelled(layout):
    """Bob's email uses its answer. Carol's states the same address as given by the request."""
    return LAYOUTS[layout](origin="request", value=[BOB])


def made_with(plan, record, mode):
    """What the steps of an accepted plan may then send, by the production form rules and write gate."""
    forms = importlib.import_module("functions_orchestration_field_requests")
    requests = forms.FieldRequests(
        read=lambda: record, update=record.update, user_id="owner", conversation_id="conversation-1",
        run_id="run-2", can_ask=True, drafts=lambda steps: [],
    )
    sent, unasked, reasons = [], [], {}
    for step in plan["steps"]:
        if not step.get("person_fields"):
            continue
        resolved = requests.resolve(step)
        unasked += [point["subject"] for point in fields.asked_points(step) if point["key"] not in resolved]
        gate = fields.PersonFieldGate(fields.gate_items(step, resolved), modes={"send_mail": mode})
        for subject in dict.fromkeys(entry["subject"] for entry in step["person_fields"]):
            parameters = {"subject": subject, "to_recipients": [BOB], "body_content": "The update."}
            if gate.check("send_mail", parameters) is None:
                gate.made("send_mail", parameters)
                sent.append(subject)
        reasons.update({entry["label"]: entry["reason"] for entry in gate.not_made()})
    return sent, unasked, reasons


@pytest.mark.parametrize("at_call", [False, True], ids=["form before the step", "form at a call"])
@pytest.mark.parametrize("mode", AUTOMATIC)
@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_calling_an_answer_the_request_does_not_give_it_to_another_email(harness, layout, mode, at_call):  # noqa: F811
    """The form's answer is Bob's, whatever origin the plan states for it on Carol's email."""
    record, plan = answered_record(at_call), relabelled(layout)
    given = importlib.import_module("functions_orchestration_field_requests").person_field_answers(record)
    kind, accepted, told, stood = plan_turn(
        harness, [plan, plan], mode=mode, original_message="Email Bob and Carol.", person_field_answers=given,
    )
    assert kind == "plan" and len(told) == 1 and fields.RULE_NOT_WRITTEN in stood
    assert fields.ADDRESS_OF_ANOTHER_ITEM in told[0] and fields.ADDRESS_NOT_WRITTEN not in told[0]
    assert recipients_of(accepted) == {"For Bob": ("answer", [BOB]), "For Carol": ("ask", None)}
    sent, unasked, reasons = made_with(accepted, record, mode)
    assert sent == ["For Bob"] and unasked == [], "nothing goes to Bob for Carol, and nobody is asked again"
    assert reasons == {"For Carol": fields.NOT_GIVEN}


@pytest.mark.parametrize("mode", AUTOMATIC)
def test_an_email_may_state_its_own_answer_as_given_by_the_request(harness, mode):  # noqa: F811
    """The person did give it for this email. Each address of the list is judged by itself."""
    typed = "ann@example.test"
    plan = plan_for("TRE-15", {
        "mail": [email("For Bob", "request", value=[BOB, typed]), email("For Carol", "ask", item=2)], "meeting": [],
    })
    given = {"answers": BOBS_ANSWER["answers"], "not_given": []}
    kind, accepted, told, _stood = plan_turn(
        harness, [plan, plan], mode=mode, original_message=f"Copy {typed}.", person_field_answers=given,
    )
    assert kind == "plan" and not any(fields.RULE_NOT_WRITTEN in text for text in told)
    assert recipients_of(accepted)["For Bob"] == ("request", [BOB, typed])


def test_each_address_is_told_with_its_own_problem(harness):  # noqa: F811
    invented, typed = "made.up@example.test", "ann@example.test"
    plan = plan_for("TRE-15", {"mail": [
        email("For Bob"), email("For Carol", "request", item=2, value=[BOB, invented, typed]),
    ], "meeting": []})
    words = fields.PersonWords([f"Email {typed}."])
    found = fields.person_field_findings(plan, offered(mode="auto_send"), BOBS_ANSWER["answers"], words=words)
    assert [(item["item"], item["problem"], item["people"]) for item in found[fields.RULE_NOT_WRITTEN]] == [
        (2, fields.ADDRESS_NOT_WRITTEN, [invented]), (2, fields.ADDRESS_OF_ANOTHER_ITEM, [BOB]),
    ]


@pytest.mark.parametrize("mode", AUTOMATIC)
@pytest.mark.parametrize("words", [
    {"original_message": f"Email {BOB} twice."},
    {"original_message": "Email Bob twice.", "clarifications": [
        {"question": "Who is it?", "action": "accept", "answer": {"who": BOB}},
    ]},
    {"original_message": "Email Bob twice.", "person_words": {"texts": [f"Send both to {BOB}."]}},
], ids=["the message", "the planner's own question", "the plan editor"])
def test_an_address_the_person_also_wrote_serves_every_email(harness, mode, words):  # noqa: F811
    kind, accepted, told, _stood = plan_turn(
        harness, [relabelled("same numbers")], mode=mode, person_field_answers=BOBS_ANSWER, **words,
    )
    assert kind == "plan" and told == []
    assert recipients_of(accepted) == {"For Bob": ("answer", [BOB]), "For Carol": ("request", [BOB])}


def test_a_reviewed_email_keeps_the_address_and_does_not_pass_it_on(harness):  # noqa: F811
    kind, accepted, told, _stood = plan_turn(
        harness, [relabelled("same numbers")], mode="draft_manual", original_message="Email Bob and Carol.",
        person_field_answers=BOBS_ANSWER,
    )
    assert kind == "plan" and told == []
    assert recipients_of(accepted)["For Carol"] == ("request", [BOB])
    assert [entry.get(fields.REVIEWED_ONLY) for entry in entries_of(accepted, "mail")] == [None, True]
    assert fields.given_addresses(accepted, BOBS_ANSWER["answers"]) == []


@pytest.mark.parametrize("mode", AUTOMATIC)
@pytest.mark.parametrize("typed", [False, True])
def test_a_plan_made_from_one_that_held_anothers_answer_does_not_keep_it(harness, mode, typed):  # noqa: F811
    """1.0.268 saved such an entry as given. Nothing in it says that a form gave the address."""
    plan = relabelled("same numbers")
    saved = {**plan, fields.PERSON_FIELDS_VERSION_KEY: fields.PERSON_FIELDS_VERSION}
    assert fields.given_addresses(saved) == [BOB]
    addresses = fields.given_addresses(saved, BOBS_ANSWER["answers"])
    kind, accepted, told, _stood = plan_turn(
        harness, [plan, plan], mode=mode, person_field_answers=BOBS_ANSWER,
        original_message=f"Email {BOB} twice." if typed else "Email Bob and Carol.",
        person_words={"texts": ["Make both shorter."], "addresses": addresses},
    )
    assert kind == "plan" and addresses == [] and len(told) == (0 if typed else 1)
    assert recipients_of(accepted)["For Carol"] == (("request", [BOB]) if typed else ("ask", None))


def test_a_copied_person_given_only_for_another_email_is_left_out_and_the_reason_is_true(harness):  # noqa: F811
    plan = plan_for("TRE-15", {"mail": [
        email("For Bob"), email("For Carol", "request", item=2, value=[CAROL]),
        stated("send_mail", "cc_recipients", "request", item=2, subject="For Carol", value=[BOB]),
    ], "meeting": []})
    _kind, accepted, told, _stood = plan_turn(
        harness, [plan, plan], mode="auto_send", original_message=f"Email {CAROL}.", person_field_answers=BOBS_ANSWER,
    )
    assert fields.ADDRESS_OF_ANOTHER_ITEM in told[0]
    note = fields.left_out_note(accepted, [{"step_id": "mail", "status": "completed"}])
    assert f"{BOB} is not copied on the email: you did not give the address for this email" in note


@pytest.mark.parametrize("value, filled", [(None, False), ([BOB], True)])
def test_an_answer_to_the_planners_own_question_is_never_filled_in(value, filled):
    answers = fields.clarification_values([{"action": "accept", "answer": {"who": BOB}}])
    given = {"value": value} if value else {}
    plan = two_steps([email("First", **given)], [email("Second", "request", value=[CAROL])])
    words = fields.PersonWords([CAROL, BOB])
    found = fields.person_field_findings(plan, offered(), answers, words=words)
    assert (fields.RULE_NOT_ANSWERED in found) is not filled
    settled = recipients_of(fields.settle_person_fields(plan, offered(), answers, words=words))
    assert settled["First"] == (("answer", [BOB]) if filled else ("ask", None))


@pytest.mark.parametrize("split", [False, True])
def test_an_answer_saved_without_a_subject_is_used_only_where_one_email_can_be_meant(split):
    answer = {"function": "send_mail", "field": "to_recipients", "item": 1, "value": [BOB]}
    single = plan_for("TRE-15", {"mail": [email(None)], "meeting": []})
    assert fields.person_field_findings(single, offered(), [answer]) == {}
    assert fields.RULE_NOT_ANSWERED in fields.person_field_findings(single, offered(), [{**answer, "one_of_several": True}])
    entries = [email("For Bob"), email("For Carol", "ask", item=2)]
    double = two_steps(entries[:1], entries[1:]) if split else plan_for("TRE-15", {"mail": entries, "meeting": []})
    assert fields.RULE_NOT_ANSWERED in fields.person_field_findings(double, offered(), [answer])


@pytest.mark.parametrize("first, second, problem", [
    (email("Update", "ask"), email("Update", "request", item=2, value=[BOB]), "subject_shared"),
    (email(None, "ask"), email("Update", "request", item=2, value=[BOB]), "subject_missing"),
    (email("Update", "request", value=[CAROL]), email("Update", "request", item=2, value=[BOB]), None),
    (email("Update", "ask"), email("Update ", "ask", item=2), "subject_shared"),
    (email("Update", "ask"), email("update", "ask", item=2), None),
])
def test_a_subject_is_needed_only_where_a_value_has_to_find_its_email(first, second, problem):
    for plan in (plan_for("TRE-15", {"mail": [first, second], "meeting": []}), two_steps([first], [second])):
        for step in plan["steps"]:
            if "person_fields" in step:
                step["person_fields"] = fields.normalize_person_fields(step["person_fields"])
        found = fields.person_field_findings(plan, offered(), words=fields.PersonWords([BOB, CAROL]))
        problems = {item["problem"] for item in found.get(fields.RULE_NOT_TOLD_APART) or ()}
        assert problems == ({problem} if problem else set())


def test_emails_the_planner_never_tells_apart_are_not_asked_for_and_the_reason_is_true(harness):  # noqa: F811
    plan = plan_for("TRE-15", {"mail": [email("Update", "ask"), email("Update", "ask", item=2)], "meeting": []})
    kind, accepted, told, stood = plan_turn(harness, [plan, plan])
    assert kind == "plan" and "subject_shared" in told[0] and fields.RULE_NOT_TOLD_APART in stood
    step = next(step for step in accepted["steps"] if step["step_id"] == "mail")
    assert fields.asked_points(step) == []
    gate = fields.PersonFieldGate(fields.gate_items(step, {}), modes={"send_mail": "auto_send"})
    assert {entry["reason"] for entry in gate.not_made()} == {fields.NOT_TOLD_APART}
    assert "another one with the same subject" in fields.not_made_text(gate.not_made()[0])


def test_a_form_names_each_email_by_its_subject():
    step = next(
        step for step in plan_for("TRE-15", {"mail": [email("For Bob", "ask"), email("For Carol", "ask", item=2)]})["steps"]
        if step["step_id"] == "mail"
    )
    question, points = fields.form_question(fields.asked_points(step), modes={"send_mail": "auto_send"})
    texts = [item["description"] for item in question["requested_schema"]["properties"].values()]
    assert 'For the email "For Bob".' in texts[0] and 'For the email "For Carol".' in texts[1]
    assert [point["subject"] for point in points] == ["For Bob", "For Carol"]


def test_an_answer_of_the_turn_is_used_as_it_was_given(harness):  # noqa: F811
    given = {"answers": [
        {"function": "send_mail", "field": "to_recipients", "item": 1, "value": [PERSON]},
        {"function": "create_calendar_invite", "field": "start_datetime", "item": 1, "value": "2026-12-18T10:00"},
        {"function": "create_calendar_invite", "field": "end_datetime", "item": 1, "value": "2026-12-18T10:30"},
    ], "not_given": []}
    plan = plan_for("TRE-15", {
        "mail": [stated("send_mail", "to_recipients", "answer", value=[PERSON])],
        "meeting": [stated("create_calendar_invite", name, "answer") for name in ("start_datetime", "end_datetime")],
    })
    kind, accepted, told, _stood = plan_turn(harness, [plan], person_field_answers=given)
    assert kind == "plan" and told == []
    assert entries_of(accepted, "mail")[0]["value"] == [PERSON]
    assert [entry["value"] for entry in entries_of(accepted, "meeting")] == ["2026-12-18T10:00", "2026-12-18T10:30"]


@pytest.mark.parametrize("mode, accepted_at_once", [("draft_manual", True), ("auto_send", False), ("draft_delayed", False)])
def test_found_is_accepted_only_where_the_person_reviews_the_item(harness, mode, accepted_at_once):  # noqa: F811
    looked_up = {**EVERY_ASK, "mail": [
        stated("send_mail", "to_recipients", "found", source="directory", value="Ada"),
    ]}
    plan = plan_for("TRE-15", looked_up)
    kind, accepted, told, _stood = plan_turn(harness, [plan, plan], mode=mode)
    assert kind == "plan" and (told == []) is accepted_at_once
    assert entries_of(accepted, "mail")[0]["origin"] == ("found" if accepted_at_once else "ask")
    if told:
        assert fields.RULE_SOURCE_NOT_ALLOWED in told[0] and "ask" in told[0]


def test_a_field_stated_only_when_requested_is_never_asked_for(harness):  # noqa: F811
    plan = plan_for("TRE-15", {**EVERY_ASK, "mail": [*EVERY_ASK["mail"], stated("send_mail", "cc_recipients")]})
    kind, accepted, told, _stood = plan_turn(harness, [plan, plan])
    assert kind == "plan" and "field_is_never_asked" in told[0]
    assert [entry["field"] for entry in entries_of(accepted, "mail")] == ["to_recipients"]


def test_the_planner_cannot_write_the_stamp_itself(harness):  # noqa: F811
    plan = {**plan_for("TRE-15", EVERY_ASK), fields.PERSON_FIELDS_VERSION_KEY: 99}
    kind, accepted, _told, _stood = plan_turn(harness, [plan])
    assert kind == "plan" and accepted[fields.PERSON_FIELDS_VERSION_KEY] == fields.PERSON_FIELDS_VERSION


# --- definitions and typed values ----------------------------------------------------------------

def test_the_catalog_gives_the_planner_the_fields_and_keeps_its_saved_form():
    actions = offered()
    projected = catalog.build_action_planner_projection(actions)
    told = projected[0]["operation_capabilities"][0]["person_fields"]
    assert told["needed"] == {"to_recipients": "people"}
    assert set(told["only_if_requested"]) == {"cc_recipients", "bcc_recipients"}
    assert "person_fields" not in projected[0]["operation_capabilities"][1]
    # The saved catalog, whose digest a waiting run is held to, is unchanged.
    assert "person_fields" not in json.dumps(actions)


def test_people_and_times_are_compared_as_values():
    recipients = fields.field_definition("send_mail", "to_recipients")
    start = fields.field_definition("create_calendar_invite", "start_datetime")
    assert fields.typed_value(recipients, "A@example.test; b@example.test") == ["a@example.test", "b@example.test"]
    assert fields.typed_value(recipients, "Write to a@example.test today") is None
    assert fields.typed_value(start, "2026-12-18") is None
    assert fields.same_moment("2026-12-18T10:00", "2026-12-18T10:00:00")
    assert fields.same_moment("2026-12-18T10:00", "2026-12-18T15:00:00+00:00", "America/New_York")
    assert not fields.same_moment("2026-12-18T10:00", "2026-12-18T10:00:00+00:00", "America/New_York")


def form_step(step_id, entries):
    return {"step_id": step_id, "capability_id": "action_invoke", "arguments": {"task": step_id}, "person_fields": entries}


def test_the_form_says_what_submitting_it_does_in_each_mode():
    points = fields.asked_points(form_step("mail", [{**EVERY_ASK["mail"][0], "item": 1}]))
    messages = {
        mode: fields.form_question(points, modes={"send_mail": mode})[0]["message"]
        for mode in ("draft_manual", "draft_delayed", "auto_send")
    }
    assert "Nothing is sent until you approve the email" in messages["draft_manual"]
    assert "without waiting for your approval" in messages["draft_delayed"]
    assert "without an approval card" in messages["auto_send"]
    assert all("continue without them" in message for message in messages.values())


def test_with_several_items_one_may_be_left_empty_and_none_may_be_half_given():
    points = [
        *fields.asked_points(form_step("mail", EVERY_ASK["mail"])),
        *fields.asked_points(form_step("meeting", EVERY_ASK["meeting"])),
    ]
    question, named = fields.form_question(points, modes={})
    assert question["requested_schema"]["required"] == []
    names = {point["field"]: point["name"] for point in named}
    values, problem = fields.form_values(named, {names["to_recipients"]: [PERSON]})
    assert problem is None and list(values.values()) == [[PERSON]]
    _values, half = fields.form_values(named, {names["start_datetime"]: "2026-12-18T10:00"})
    assert half.startswith("Give every detail of the calendar invite")
    _values, backwards = fields.form_values(named, {
        names["start_datetime"]: "2026-12-18T10:00", names["end_datetime"]: "2026-12-18T09:00",
    })
    assert backwards == "The end must be after the start."


def test_every_reason_an_item_was_not_made_reads_as_a_sentence():
    for reason in fields.NOT_MADE_REASONS:
        text = fields.not_made_text({"function": "send_mail", "item": 1, "reason": reason, "fields": ["to_recipients"]})
        assert text.startswith("The email was not made: ") and text.endswith(".") and "{" not in text


@pytest.mark.parametrize("function, name", [("send_mail", "email"), ("create_calendar_invite", "calendar invite")])
def test_only_a_further_call_for_an_item_that_was_made_reads_as_a_further_one(function, name):
    """Item 0 alone does not say so: a call left without a needed field has it too, and nothing was made."""
    starts = {}
    for reason in fields.NOT_MADE_REASONS:
        entry = {"function": function, "item": 0, "reason": reason, "fields": [], "label": "Update"}
        starts[reason] = fields.not_made_text(entry).partition(' "Update" was not made: ')[0]
    further = starts.pop(fields.VALUES_NOT_USED)
    assert further == f"A further {name}"
    assert set(starts.values()) == {f"The {name}"}


def test_steps_that_ask_run_after_the_others_and_keep_their_place():
    steps = [
        {"step_id": "a"}, {"step_id": "b", "depends_on": ["a"]}, {"step_id": "c", "depends_on": ["b"]}, {"step_id": "d"},
    ]
    order = fields.execution_order(steps, lambda step: step["step_id"] == "b")
    none_wait = fields.execution_order(steps, lambda step: False)
    assert [(index, step["step_id"]) for index, step in order] == [(0, "a"), (3, "d"), (1, "b"), (2, "c")]
    assert none_wait == list(enumerate(steps))


# --- an invite's times, where nobody sees it first (from 1.0.325) -------------------------------

START, END = "2026-12-18T10:00", "2026-12-18T10:30"
WORDS = fields.PersonWords([f"Book a review with {BOB} on 2026-12-18 from 10:00 to 10:30."])


def meeting(*people, flag=None):
    entries = [
        stated("create_calendar_invite", "start_datetime", "request", value=START),
        stated("create_calendar_invite", "end_datetime", "request", value=END),
    ]
    if people:
        entries.append(stated("create_calendar_invite", "attendee_emails", "request", value=list(people)))
    if flag is not None:
        entries.append(stated("create_calendar_invite", "include_group_members", "request", value=flag))
    return entries


def settled_times(entries, mode, answers=()):
    plan = plan_for("TRE-15", {"mail": EVERY_ASK["mail"], "meeting": entries})
    for step in plan["steps"]:
        if "person_fields" in step:
            step["person_fields"] = fields.normalize_person_fields(step["person_fields"])
    fields.settle_person_fields(plan, offered(mode=mode), answers, words=WORDS)
    step = next(step for step in plan["steps"] if step["step_id"] == "meeting")
    return step, {
        entry["field"]: entry for entry in step["person_fields"] if entry["field"] in ("start_datetime", "end_datetime")
    }


@pytest.mark.parametrize("mode", AUTOMATIC)
@pytest.mark.parametrize("others", [[BOB], [], True], ids=["a person", "group only", "both"])
def test_an_invite_to_others_that_goes_out_by_itself_has_its_times_confirmed(mode, others):
    entries = meeting(*others) if isinstance(others, list) and others else meeting(
        *([BOB] if others is True else []), flag=True,
    )
    step, times = settled_times(entries, mode)
    assert {entry["origin"] for entry in times.values()} == {"ask"}
    assert (times["start_datetime"]["proposed"], times["end_datetime"]["proposed"]) == (START, END)
    question, _points = fields.form_question(fields.asked_points(step), modes={"create_calendar_invite": mode})
    properties = {item["title"]: item for item in question["requested_schema"]["properties"].values()}
    start = properties["When does the event start?"]
    assert start["default"] == START and "Filled in with the time the plan read" in start["description"]


@pytest.mark.parametrize("mode, entries", [
    ("draft_manual", meeting(BOB)), ("auto_send", meeting()), ("auto_send", meeting(fields.SELF)),
    ("auto_send", meeting(flag=False)),
], ids=["a card", "own calendar", "only the person", "group not invited"])
def test_an_invite_someone_sees_first_or_for_the_persons_own_calendar_keeps_its_times(mode, entries):
    _step, times = settled_times(entries, mode)
    assert [(entry["origin"], entry["value"]) for entry in times.values()] == [("request", START), ("request", END)]


def test_a_confirmed_time_is_used_once_the_person_answered_for_that_invite():
    answers = [
        {"function": "create_calendar_invite", "field": "start_datetime", "item": 1, "value": "2026-12-18T11:00"},
        {"function": "create_calendar_invite", "field": "end_datetime", "item": 1, "value": "2026-12-18T11:30"},
    ]
    _step, times = settled_times(meeting(BOB), "auto_send", answers)
    assert [(entry["origin"], entry["value"]) for entry in times.values()] == [
        ("answer", "2026-12-18T11:00"), ("answer", "2026-12-18T11:30"),
    ]


def test_a_planner_cannot_fill_in_the_form_itself():
    entry = stated("create_calendar_invite", "start_datetime", "ask", proposed="2030-01-01T09:00")
    assert fields.normalize_person_fields([entry])[0]["proposed"] == "2030-01-01T09:00"
    plan = plan_for("TRE-15", {"mail": EVERY_ASK["mail"], "meeting": [
        entry, stated("create_calendar_invite", "end_datetime", "ask"),
    ]})
    fields.settle_person_fields(plan, offered(mode="auto_send"))
    assert all("proposed" not in entry for entry in entries_of(plan, "meeting"))


@pytest.mark.parametrize("value, proposed", [
    ("2026-12-18T10:00", "2026-12-18T10:00"), ("2026-12-18T10:00:00", "2026-12-18T10:00"),
    ("2026-12-18T10:00:30", None), ("2026-12-18T10:00:00+00:00", None), ("tomorrow", None),
])
def test_only_a_time_the_form_shows_as_it_is_is_filled_in(value, proposed):
    assert fields.form_moment(value) == proposed


# --- an agent's step states what it sends (from 1.0.325) ----------------------------------------

def agent_step(entries=None, intent="operate"):
    step = {
        "step_id": "agent", "capability_id": "agent_invoke", "title": "Agent",
        "arguments": {"agent_name": "mail_agent", "task": "Send it.", "execution_intent": intent},
    }
    if entries is not None:
        step["person_fields"] = entries
    return step


def test_an_agent_that_may_send_is_shown_its_fields_and_its_step_states_them():
    registry = importlib.import_module("functions_orchestration_registry")
    agents = [
        {"name": "mail_agent", "agent_type": "local", "actions_to_load": ["mail"]},
        {"name": "reader", "agent_type": "local", "actions_to_load": []},
        {"name": "remote", "agent_type": "aifoundry", "actions_to_load": ["mail"]},
    ]
    projected = {agent["name"]: agent for agent in registry.build_agent_planner_projection(agents)}
    assert set(projected["mail_agent"]["may_send"]) == {"send_mail", "create_calendar_invite"}
    assert "may_send" not in projected["reader"] and "may_send" not in projected["remote"]
    actions = fields.agent_send_entries(list(projected.values()))
    assert set(fields.step_functions(agent_step([]), actions)) >= {"send_mail", "create_calendar_invite"}
    assert fields.step_functions(agent_step([], "gather"), actions) == {}
    schema = importlib.import_module("functions_orchestration_schema")
    assert schema._person_fields({"person_fields": [stated("send_mail", "to_recipients")]}, "agent_invoke")


def test_an_agents_emails_are_held_as_ones_nobody_sees_first():
    actions = fields.agent_send_entries([{"name": "mail_agent", "may_send": fields.agent_may_send()}])
    plan = {"steps": [agent_step([stated("send_mail", "to_recipients", "found", source="directory", value="Ada")])]}
    assert fields.RULE_SOURCE_NOT_ALLOWED in fields.person_field_findings(plan, actions)


def test_an_agents_own_actions_decide_its_modes_and_one_that_sends_by_itself_wins():
    capabilities = [
        {"function_name": "send_mail", "delivery_mode": "draft_manual"},
        {"function_name": "send_mail", "delivery_mode": "auto_send"},
        {"function_name": "create_calendar_invite", "delivery_mode": "draft_manual"},
    ]
    modes = fields.step_functions(agent_step([]), [fields.agent_send_entry("mail_agent", capabilities)])
    assert (modes["send_mail"], modes["create_calendar_invite"]) == ("auto_send", "draft_manual")


def test_a_remote_agents_step_is_said_to_be_unchecked():
    assert fields.unchecked_note([{"step_id": "a"}]) == ""
    note = fields.unchecked_note([{"step_id": "a", fields.REMOTE_UNCHECKED: True}])
    assert note.startswith("Not checked:") and "people, dates and times" in note


if __name__ == "__main__":
    sys.exit(pytest.main([os.path.abspath(__file__), "-q"]))
