#!/usr/bin/env python3
# test_orchestration_run25_approval_item.py
"""
Functional test for an email or a meeting the user asked to have prepared for approval.
Version: 1.0.270
Implemented in: 1.0.270

This test ensures, on the scrubbed turns of TRE-15 and OIG-10 in run 25 (run25_person_fields.json),
that the planner is told which actions hold an email or an invite for approval and may declare each
as an ``approval_item``; that only an action step that holds it can deliver one; that where none
does the item is unavailable and its draft belongs in the answer; that a finished run says each item
is prepared only when its step's own calls put it on a card, so one card of two, or an email in
place of a meeting, never reads as delivered; that going on without giving a recipient completes the
turn with the draft, no card and the reason said once; and that an item promised for approval is
never sent by an action that stopped holding it. The model, the action's own call and storage are
the only doubles.
"""

import importlib
import json
import os
import sys

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(TESTS_DIR)

from test_orchestration_harness_execution import initialized_application  # noqa: E402,F401 (fixture)
from test_action_credentials_orchestration_continuation import harness, initialized_continuation  # noqa: E402,F401
from test_orchestration_person_fields import (  # noqa: E402
    CALENDAR, CASES, EVERY_ASK, MAIL, offered, plan_for, plan_turn,
)
from test_orchestration_step_field_form import PERSON, World, ask, operate  # noqa: E402

import functions_orchestration_approval_items as approval  # noqa: E402
import functions_orchestration_deliverables as deliverables  # noqa: E402

HOLDING = "draft_manual"


def declared(identifier, item=None, **extra):
    """One deliverable as a planner writes it: an approval item, or the answer."""
    kind = {"kind": "approval_item", "item": item} if item else {"kind": "answer"}
    return {
        "id": identifier, **kind, "requested": "explicit", "description": f"The {identifier.replace('_', ' ')}",
        "status": "planned", **extra,
    }


def saved_case_plan(case, *, email=None, meeting=None, delivers=True):
    """The turn's plan with both items declared, each delivered by its own step."""
    plan = plan_for(case, EVERY_ASK)
    plan["deliverables"] = [
        declared("summary_email", "email", **(email or {})), declared("review_meeting", "meeting", **(meeting or {})),
        declared("reply"),
    ]
    produced = {"mail": ["summary_email"], "meeting": ["review_meeting"], "reply": ["reply"]}
    for step in plan["steps"]:
        if delivers and step["step_id"] in produced:
            step["delivers"] = produced[step["step_id"]]
    return plan


def receipt(function, card, *, subject="Update", mode=HOLDING, **result):
    """What a step keeps of one call, as the Microsoft 365 plugin returns it."""
    return {"function_name": f"mail-action:{function}", "result": {
        "operation": function, "delivery_mode": mode, "pending_user_action": True,
        "pending_action": {"id": card, "subject": subject, "status": "pending"}, **result,
    }}


# --- the two saved turns, through the real planner loop -------------------------------------------

@pytest.mark.parametrize("case", sorted(CASES))
def test_the_saved_turn_is_told_which_actions_hold_each_item_and_its_plan_is_accepted(harness, case):  # noqa: F811
    kind, plan, told, stood = plan_turn(harness, [saved_case_plan(case)], case=case)
    assert (kind, told, stood) == ("plan", [], [])
    context = json.dumps(harness.model_calls[0]["messages"])
    assert "approval_item" in context and MAIL in context and CALENDAR in context
    by_step = {step["step_id"]: step.get("delivers") for step in plan["steps"]}
    assert by_step["mail"] == ["summary_email"] and by_step["meeting"] == ["review_meeting"]
    assert approval.approval_functions(plan) == {"mail": {"send_mail"}, "meeting": {"create_calendar_invite"}}


def test_the_catalog_names_what_each_function_makes_for_approval():
    catalog = importlib.import_module("functions_action_catalog")
    projected = catalog.build_action_planner_projection(offered())
    items = {
        entry["function_name"]: entry.get("item") for action in projected for entry in action["operation_capabilities"]
    }
    assert items == {"send_mail": "email", "create_calendar_invite": "meeting", "search_users": None}
    # The saved catalog, whose digest a waiting run is held to, is as it was.
    assert "item" not in offered()[0]["operation_capabilities"][0]


def test_a_single_item_of_each_kind_is_tied_to_the_one_step_that_holds_it(harness):  # noqa: F811
    _kind, plan, told, _stood = plan_turn(harness, [saved_case_plan("TRE-15", delivers=False)])
    assert told == []
    assert {step["step_id"]: step.get("delivers") for step in plan["steps"]}["meeting"] == ["review_meeting"]


@pytest.mark.parametrize("mode", ["auto_send", "draft_delayed"])
def test_an_action_that_sends_by_itself_makes_the_item_unavailable(harness, mode):  # noqa: F811
    reason = {"status": "unavailable", "unavailable_reason": "approval_hold_not_configured"}
    answer_only = saved_case_plan("TRE-15", email=reason, meeting=reason, delivers=False)
    answer_only["steps"] = [step for step in answer_only["steps"] if step["step_id"] not in ("mail", "meeting")]
    answer_only["steps"][-1]["inputs"] = {"draft": {"binding": {
        "version": "orchestration-input-binding-v1", "step_id": answer_only["steps"][0]["step_id"],
        "output_name": "answer", "existing_result": None,
    }, "allow_partial": False}}
    kind, plan, told, _stood = plan_turn(harness, [saved_case_plan("TRE-15"), answer_only], mode=mode)
    assert kind == "plan" and len(told) == 1 and "approval_item" in told[0]
    assert [step["capability_id"] for step in plan["steps"]] == ["compose", "compose"]
    reply = plan["steps"][-1]
    guidance = "\n".join(deliverables.compose_deliverable_guidance(reply, []))
    assert guidance.count("Write its complete draft in this answer") == 2
    notes = deliverables.delivery_notes(plan, {step["step_id"]: "completed" for step in plan["steps"]})
    assert notes.count("Not available") == 2 and "holds it for your approval" in notes


# --- what may be declared, and by which step ------------------------------------------------------

def truth(actions=None, available=("compose", "action_invoke"), unavailable=None):
    return deliverables.build_deliverable_availability(
        {}, capabilities=[{"id": name} for name in available], unavailable=unavailable,
        actions=offered() if actions is None else actions,
    )


def compiled(entries, steps, availability):
    """One compile, as ``(deliverables, rule)``: the rule of the refusal, or None."""
    try:
        found = deliverables.compile_deliverables(
            entries, steps, final_response={
                "version": "orchestration-input-binding-v1", "step_id": "reply", "output_name": "answer",
                "existing_result": None,
            }, availability=availability,
        )
    except deliverables.DeliverableError as error:
        return None, error.rule
    return found, None


def steps_of(mail_step):
    plan = plan_for("TRE-15")
    steps = [step for step in plan["steps"] if step["step_id"] in ("draft_reviewer_materials", "reply")]
    steps[1]["inputs"] = {"mail": plan["steps"][-1]["inputs"]["mail"]}
    steps[1]["delivers"] = ["reply"]
    return [steps[0], {"inputs": {}, "role": "gather", **mail_step, "step_id": "mail", "delivers": ["note"]}, steps[1]]


def action_step(ref=MAIL, intent="operate"):
    return {"capability_id": "action_invoke", "arguments": {"action_ref": ref, "execution_intent": intent, "task": "x"}}


@pytest.mark.parametrize("step, rule", [
    (action_step(), None),
    (action_step(intent="gather"), "approval_item_producer_mismatch"),
    # The calendar's action holds invites, not emails.
    (action_step(ref=CALENDAR), "approval_item_producer_mismatch"),
    # What an agent's operation did is known only once it has run.
    ({"capability_id": "agent_invoke", "arguments": {"agent_name": "a", "execution_intent": "operate"}},
     "approval_item_producer_mismatch"),
])
def test_only_an_action_step_that_holds_the_item_delivers_it(step, rule):
    _found, refused = compiled([declared("note", "email"), declared("reply")], steps_of(step), truth())
    assert refused == rule


@pytest.mark.parametrize("entry, rule", [
    ({"item": "letter"}, "invalid_approval_item"),
    ({"item": None}, "invalid_approval_item"),
    ({"requested": "suggested"}, "suggested_approval_item"),
    ({"quantity": 2}, "invalid_quantity"),
    ({"status": "unavailable", "unavailable_reason": "approval_hold_not_configured"}, "unavailable_deliverable_produced"),
])
def test_an_item_is_declared_one_at_a_time_and_only_when_asked_for(entry, rule):
    note = {**declared("note", "email"), **entry}
    _found, refused = compiled([note, declared("reply")], steps_of(action_step()), truth())
    assert refused == rule


def test_the_item_key_belongs_to_approval_items_only():
    _found, refused = compiled(
        [declared("note", "email"), {**declared("reply"), "item": "email"}], steps_of(action_step()), truth(),
    )
    assert refused == "item_not_for_approval"


def test_a_saved_plan_is_accepted_whatever_the_actions_do_now():
    found, refused = compiled([declared("note", "email"), declared("reply")], steps_of(action_step()), None)
    assert refused is None and found[0]["item"] == "email"


def test_the_truth_gives_a_closed_reason_where_no_action_holds_the_item():
    none_holds = truth(actions=offered(mode="auto_send"))["approval_item"]
    switched_off = truth(
        available=("compose",), unavailable={"action_invoke": "not_enabled_for_orchestration"},
    )["approval_item"]
    both = truth()["approval_item"]
    assert {entry["reason"] for entry in none_holds.values()} == {"approval_hold_not_configured"}
    assert {entry["reason"] for entry in switched_off.values()} == {"capability_not_enabled_for_orchestration"}
    assert both["email"]["action_refs"] == [MAIL] and both["meeting"]["action_refs"] == [CALENDAR]


# --- what was made, read from the step's own calls ------------------------------------------------

def test_only_a_call_that_waits_on_a_card_counts_and_the_same_card_counts_once():
    found = approval.held_items([
        receipt("send_mail", "card-1"), receipt("send_mail", "card-1"),
        receipt("send_mail", "card-2", mode="draft_delayed"),
        receipt("send_mail", "card-3", error="forbidden"),
        {"function_name": "mail-action:send_mail", "result": {"delivery_mode": "auto_send", "mail_send_status": "sent"}},
        {"function_name": "mail-action:get_my_messages", "result": {"value": []}}, None,
    ])
    assert [(entry["item"], entry["card"]) for entry in found] == [("email", "card-1")]


def run_plan(*items, stated=(), step="mail"):
    """A saved plan in which one step delivers every item given."""
    return {
        "deliverables": [declared(f"item_{number}", item) for number, item in enumerate(items, 1)],
        "steps": [{
            "step_id": step, "capability_id": "action_invoke", "enabled": True,
            "delivers": [f"item_{number}" for number in range(1, len(items) + 1)], "person_fields": list(stated),
        }],
    }


def stated_email(number):
    return {"function": "send_mail", "field": "to_recipients", "origin": "request", "item": number, "value": [PERSON]}


@pytest.mark.parametrize("plan, receipts, states", [
    (run_plan("email", "email"), ["send_mail", "send_mail"], ["delivered", "delivered"]),
    # One card of two: neither is stated as delivered.
    (run_plan("email", "email"), ["send_mail"], ["not_delivered", "not_delivered"]),
    # One deliverable for a step that was to make two.
    (run_plan("email", stated=[stated_email(1), stated_email(2)]), ["send_mail"], ["not_delivered"]),
    # The step's model chose the other function.
    (run_plan("meeting"), ["send_mail"], ["not_delivered"]),
    (run_plan("email", "meeting"), ["send_mail"], ["delivered", "not_delivered"]),
])
def test_an_item_is_delivered_only_when_every_card_of_its_kind_was_made(plan, receipts, states):
    cards = approval.held_items([receipt(name, f"card-{number}") for number, name in enumerate(receipts)])
    found = approval.approval_delivery(plan, {"mail": "completed"}, {"mail": cards})
    assert [entry["state"] for entry in found] == states
    notes = deliverables.delivery_notes(plan, {"mail": "completed"}, visual_states=found)
    assert notes.count("Not delivered") == states.count("not_delivered")


def test_a_step_that_failed_after_making_a_card_does_not_deny_the_card():
    found = approval.approval_delivery(run_plan("email"), {"mail": "failed"}, {"mail": []})
    assert found[0]["state"] == "not_delivered" and "still yours to approve or cancel" in found[0]["message"]


def test_a_reason_already_in_the_reply_is_not_said_twice_and_one_that_is_missing_is_said():
    plan, done = run_plan("email", "email"), {"mail": "completed"}
    one = {"mail": approval.held_items([receipt("send_mail", "card-1")])}
    told = approval.approval_delivery(plan, done, one, {"mail": [("send_mail", "The email \"B\" was not made: why.")]})
    silent = approval.approval_delivery(plan, done, {"mail": []}, {"mail": [("send_mail", "The email \"B\" was not made.")]})
    assert deliverables.delivery_notes(plan, done, visual_states=told) == ""
    assert told[0]["message"] == 'Only 1 of 2 emails are on approval cards. The email "B" was not made: why.'
    assert deliverables.delivery_notes(plan, done, visual_states=silent).count("Not delivered") == 2


def test_the_answers_check_is_given_each_card_and_that_nothing_was_sent():
    claim_check = importlib.import_module("functions_claim_check")
    outputs = approval.held_outputs([{"operation_receipts": [receipt("send_mail", "card-1")]}, "text", None])
    listed = claim_check.delivered_outputs(outputs)
    assert [entry["kind"] for entry in listed] == ["approval_item"]
    assert 'Email "Update"' in listed[0]["description"] and "has not been sent" in listed[0]["description"]


def test_a_later_turn_is_told_the_item_by_its_kind():
    context = importlib.import_module("functions_orchestration_context")
    found = context._outcome_deliverables({"deliverable_states": [
        {"id": "note", "kind": "approval_item", "state": "not_delivered", "message": "x"}, {"id": "c", "state": "delivered"},
    ]})
    assert [(entry["kind"], entry["state"]) for entry in found] == [
        ("approval_item", "not_delivered"), ("visual", "delivered"),
    ]


# --- a whole run ----------------------------------------------------------------------------------

@pytest.fixture
def world(harness, monkeypatch):  # noqa: F811
    """A run whose action keeps a receipt for each email and invite it made, as the real one does."""
    world = World(harness, monkeypatch)
    actions = importlib.import_module("functions_orchestration_actions")
    invoke = actions.invoke_action

    async def with_receipts(*args, **kwargs):
        before = len(world.made)
        result = await invoke(*args, **kwargs)
        result["operation_receipts"] = [
            receipt(function, f"card-{number}", subject=values.get("subject") or "Update")
            for number, (function, values) in enumerate(world.made[before:], before + 1)
        ]
        return result

    monkeypatch.setattr(actions, "invoke_action", with_receipts)
    return world


def promise(world, steps, entries):
    """Save the run's plan with these approval items, each on the step named for it."""
    for step in steps:
        step["delivers"] = [identifier for identifier, _item, owner in entries if owner == step["step_id"]]
    normalize = world.harness.schema.normalize_plan

    def with_items(raw, *args, **kwargs):
        raw["deliverables"] = [*(declared(name, item) for name, item, _owner in entries), declared("reply")]
        return normalize(raw, *args, **kwargs)

    world.monkeypatch.setattr(world.harness.schema, "normalize_plan", with_items)
    world.save(steps, replies=["The prepared update.", "The reply."])


def states(world):
    return {entry["id"]: entry["state"] for entry in world.harness.read()["deliverable_states"]}


def test_an_answered_form_makes_both_cards_and_both_read_as_prepared(world):
    promise(world, [
        operate("mail", ask("send_mail", "to_recipients")),
        operate("meeting", ask("create_calendar_invite", "start_datetime", "end_datetime")),
    ], [("summary_email", "email", "mail"), ("review_meeting", "meeting", "meeting")])
    world.start()
    world.answer({
        world.named("to_recipients"): [PERSON], world.named("start_datetime"): "2026-12-18T10:00",
        world.named("end_datetime"): "2026-12-18T10:30",
    })
    world.continue_answered()
    assert world.harness.read()["status"] == "completed"
    assert states(world) == {"summary_email": "delivered", "review_meeting": "delivered"}
    assert "Not delivered" not in world.reply() and "Not sent or created" not in world.reply()


def test_continuing_without_answers_completes_with_the_draft_no_card_and_one_reason(world):
    promise(world, [operate("mail", ask("send_mail", "to_recipients"))], [("summary_email", "email", "mail")])
    world.start()
    world.answer(action="decline")
    world.continue_answered()
    record = world.harness.read()
    assert record["status"] == "completed" and world.made == []
    assert states(world) == {"summary_email": "not_delivered"}
    assert "noted" not in record["deliverable_states"][0]
    assert world.reply().count("you chose to continue without giving the recipient") == 1
    assert "Not delivered" not in world.reply()
    assert "The prepared update." in json.dumps(world.harness.model_calls[-1]["messages"])


def test_a_meeting_that_ends_as_an_email_is_not_a_meeting(world):
    entries = [
        {"function": "create_calendar_invite", "field": name, "origin": "request", "item": 1, "value": value}
        for name, value in (("start_datetime", "2026-12-18T10:00"), ("end_datetime", "2026-12-18T10:30"))
    ]
    promise(world, [operate("meeting", [*entries, stated_email(1)])], [("review_meeting", "meeting", "meeting")])
    world.model = lambda task: [("send_mail", {"to_recipients": [PERSON], "subject": "Update"})]
    world.start()
    assert world.harness.read()["status"] == "completed" and [name for name, _values in world.made] == ["send_mail"]
    assert states(world) == {"review_meeting": "not_delivered"}
    assert "No approval card was made for it." in world.reply()


@pytest.mark.parametrize("stated", [[stated_email(1)], ask("send_mail", "to_recipients")], ids=["written", "asked"])
@pytest.mark.parametrize("mode", ["auto_send", "draft_delayed"])
def test_an_item_promised_for_approval_is_never_sent_by_an_action_that_stopped_holding_it(world, mode, stated):
    """Also where the person wrote the address: only the promise stands between the call and the send.

    Where the recipient is still to be asked for, nobody is asked about an email that is not made.
    """
    promise(world, [operate("mail", stated)], [("summary_email", "email", "mail")])
    for entry in world.catalog[0]["operation_capabilities"]:
        entry["delivery_mode"] = mode
    world.start()
    assert world.harness.read()["status"] == "completed" and world.made == []
    assert "its action no longer holds it for your approval" in world.reply()


def test_the_step_that_writes_the_reply_has_its_check_told_of_the_card(world, monkeypatch):
    composition = importlib.import_module("functions_orchestration_composition")
    given, real = [], composition._delivered_outputs

    def delivered_outputs(*args, **kwargs):
        given.append(real(*args, **kwargs))
        return given[-1]

    monkeypatch.setattr(composition, "_delivered_outputs", delivered_outputs)
    world.harness.settings["enable_chat_orchestration_completeness_check"] = True
    promise(world, [operate("mail", [stated_email(1)])], [("summary_email", "email", "mail")])
    world.start()
    assert states(world) == {"summary_email": "delivered"}
    assert [entry["kind"] for entry in given[-1]] == ["approval_item"]


def test_a_request_to_send_now_is_unchanged(harness, monkeypatch):  # noqa: F811
    """No item is declared, so an action that sends by itself sends as it did."""
    sending = World(harness, monkeypatch, mode="auto_send")
    sending.save([operate("mail", [stated_email(1)])], replies=["The prepared update.", "The reply."])
    sending.start()
    assert sending.harness.read()["status"] == "completed"
    assert [name for name, _values in sending.made] == ["send_mail"]
    assert sending.harness.read()["deliverable_states"] == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
