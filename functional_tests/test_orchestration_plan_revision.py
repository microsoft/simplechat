#!/usr/bin/env python3
# test_orchestration_plan_revision.py
"""
Functional test for the plan a planner writes to follow a failed attempt.
Version: 1.0.221
Implemented in: 0.261.552
Engine fault code expected from: 1.0.221

This test ensures that a failed attempt whose plan cannot usefully be run again is followed
by a plan the planner writes from how each step ended; that the planner is given the
completed steps, the failed steps with what their authors were last told, and the
deliverables; that a completed step is kept exactly as it ran and a step that runs now gets
a step ID of its own; that a revised plan which changes a completed step, drops a
deliverable without stating it, names a source or a capability outside the approved plan,
or adds a step that acts outside the conversation is refused with the names; that the plans
the server writes itself pass the same check; that one place chooses who writes the next
plan and the round limit holds; and that the whole path runs on the real services: a
calculation that fails, the revision with one correction, the next attempt, and the reply.
"""

import importlib
import json
import os
import sys
from copy import copy, deepcopy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_deliverables import _claim_retry  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import (  # noqa: E402
    compose_step, input_binding, native_step,
)

schema = importlib.import_module("functions_orchestration_schema")
successor = importlib.import_module("functions_orchestration_plan_successor")
progress = importlib.import_module("functions_orchestration_progress")
turn_ledger = importlib.import_module("functions_orchestration_turn_ledger")


def _binding(step_id, output_name):
    return {"existing_result": None, "output_name": output_name, "step_id": step_id,
            "version": "orchestration-input-binding-v1"}


def _step(step_id, capability_id, *, inputs=None, arguments=None, outputs=None, delivers=None, role="reason"):
    return {
        "step_id": step_id, "capability_id": capability_id, "title": step_id, "rationale": "",
        "role": role, "enabled": True, "optional": False, "status": "pending", "estimated_cost": "low",
        "depends_on": sorted({value["binding"]["step_id"] for value in (inputs or {}).values()}),
        "inputs": inputs or {}, "outputs": outputs or [{"kind": "markdown-v1", "name": "answer"}],
        "arguments": arguments or {}, **({"delivers": list(delivers)} if delivers else {}),
    }


def _approved():
    """Search a file, calculate over a table, write an answer and a workbook."""
    return {
        "kind": "plan", "planner_contract_version": 2, "plan_id": "plan-1", "run_id": "run-1", "revision": 0,
        "conversation_id": "conversation-1", "user_id": "owner", "turn_id": "turn-1",
        "deliverables": [
            {"id": "summary", "kind": "answer", "requested": "explicit", "status": "planned",
             "description": "The overpayment total and how it was worked out."},
            {"id": "workbook", "kind": "file", "format": "xlsx", "requested": "explicit", "status": "planned",
             "description": "A workbook of the overpaid orders."},
        ],
        "steps": [
            _step("find_policy", "document_search", role="gather", arguments={
                "query": "payment tolerance", "document_ids": ["doc-policy"],
            }, outputs=[{"kind": "structured-v1", "name": "prepared"}]),
            _step("overpayments", "tabular_analyze", arguments={
                "question": "Payments above their order.", "document_ids": ["doc-orders", "doc-payments"],
            }, outputs=[{"kind": "records-v1", "name": "records"}]),
            _step("answer", "compose", delivers=["summary"], inputs={
                "policy": {"allow_partial": False, "binding": _binding("find_policy", "prepared")},
                "rows": {"allow_partial": False, "binding": _binding("overpayments", "records")},
            }, arguments={"instruction": "State the overpayment total.", "knowledge_basis": "sources"}),
            _step("render_workbook", "render_file", role="render", delivers=["workbook"], outputs=[], inputs={
                "source": {"allow_partial": False, "binding": _binding("overpayments", "records")},
            }, arguments={"file_name": "Overpaid.xlsx", "output_format": "xlsx", "profile": "tabular_records_v1"}),
        ],
        "final_response": _binding("answer", "answer"),
    }


FINDING = {
    "author": "program_author", "code": "relational_expression_invalid", "rule": "status_value_never_held",
    "detail": {"feedback": {"column": "allocation_status", "values_this_column_holds": ["complete"]}},
}


def _failed_record():
    return {
        "id": "run-2", "status": "failed", "attempt_index": 2, "retry_of_run_id": "run-1",
        "seeds": {"document_ids": ["doc-orders", "doc-payments", "doc-policy"]},
        "plan": _approved(),
        "execution_steps": [
            {"step_id": "find_policy", "capability_id": "document_search", "status": "completed"},
            {"step_id": "overpayments", "capability_id": "tabular_analyze", "status": "failed", "failure": {
                "code": "step_failed", "calculation_cause": "calculation_program_invalid", "repeats_on_retry": True,
            }},
            {"step_id": "answer", "capability_id": "compose", "status": "skipped",
             "failure": {"code": "dependency_unavailable"}},
            {"step_id": "render_workbook", "capability_id": "render_file", "status": "skipped",
             "failure": {"code": "dependency_unavailable"}},
        ],
    }


def _revision(**overrides):
    record = _failed_record()
    return successor.PlanRevision(
        record, record["execution_steps"], {"find_policy"}, findings={"overpayments": FINDING},
        round_number=2, round_limit=2, **overrides,
    )


def _revised_plan(*, steps=None, deliverables=None, not_delivered=None, final="answer_v3"):
    """A validated plan as the planner path would hand it to the check."""
    plan = _approved()
    kept = plan["steps"][0]
    plan["steps"] = [kept] + (steps if steps is not None else [
        _step("answer_v3", "compose", delivers=["summary"], inputs={
            "policy": {"allow_partial": False, "binding": _binding("find_policy", "prepared")},
        }, arguments={"instruction": "Say the total could not be established.", "knowledge_basis": "sources"}),
    ])
    if deliverables is not None:
        plan["deliverables"] = deliverables
    plan["final_response"] = _binding(final, "answer")
    if not_delivered is not None:
        plan["not_delivered"] = not_delivered
    return plan


def _rule(call):
    with pytest.raises(schema.PlanValidationError) as refused:
        call()
    assert refused.value.code == successor.PLAN_REVISION_CODE
    assert refused.value.feedback["rule"] == refused.value.rule
    return refused.value


def test_the_planner_is_given_how_each_step_ended():
    context = _revision().context()
    assert [step["step_id"] for step in context["approved_plan"]["steps"]] == [
        "find_policy", "overpayments", "answer", "render_workbook",
    ]
    assert context["attempt"] == {"number": 2, "next": 3, "last": 3}
    assert context["completed_steps"] == [{
        "step_id": "find_policy", "capability_id": "document_search", "result": "complete",
        "outputs": [{"name": "prepared", "kind": "structured-v1"}],
    }]
    failed = context["failed_steps"]
    assert [step["step_id"] for step in failed] == ["overpayments"]
    # The failure in the application's own words, and the finding its author was last given.
    assert failed[0]["failure"]["calculation_cause"] == "calculation_program_invalid"
    assert failed[0]["failure"]["repeats_on_retry"] is True and failed[0]["failure"]["message"]
    assert failed[0]["finding"] == FINDING
    assert context["steps_not_run"] == [
        {"step_id": "answer", "capability_id": "compose", "because": "a_step_it_reads_did_not_complete"},
        {"step_id": "render_workbook", "capability_id": "render_file", "because": "a_step_it_reads_did_not_complete"},
    ]
    assert [(item["id"], item["kind"], item.get("format")) for item in context["deliverables"]] == [
        ("summary", "answer", None), ("workbook", "file", "xlsx"),
    ]
    # A finding too large to show whole is named by its code, never cut.
    large = {**FINDING, "detail": {"values": ["x" * 80] * 200}}
    record = _failed_record()
    shown = successor.PlanRevision(
        record, record["execution_steps"], {"find_policy"}, findings={"overpayments": large},
    ).context()["failed_steps"][0]["finding"]
    assert shown == {
        "author": "program_author", "code": "relational_expression_invalid", "rule": "status_value_never_held",
        "detail_not_shown": "larger_than_this_request_carries",
    }


def test_a_kept_step_is_the_saved_one_and_a_step_that_runs_now_gets_its_own_id():
    revision = _revision()
    reply = {
        "kind": "plan", "not_delivered": ["workbook"],
        "steps": [
            # The planner rewrote a completed step; the saved one is used.
            {"step_id": "find_policy", "capability_id": "document_search", "arguments": {"query": "something else"}},
            # It kept the IDs of steps that did not complete; each gets an ID of its own.
            {"step_id": "overpayments", "capability_id": "tabular_analyze", "arguments": {"question": "Another way."}},
            {"step_id": "answer", "capability_id": "compose", "depends_on": ["overpayments", "find_policy"], "inputs": {
                "rows": {"binding": {"step_id": "overpayments", "output_name": "records"}},
                "policy": {"binding": {"step_id": "find_policy", "output_name": "prepared"}},
            }},
        ],
        "final_response": {"step_id": "answer", "output_name": "answer"},
    }
    merged = revision.merge(reply)
    assert "not_delivered" not in merged and revision.declared_not_delivered == ["workbook"]
    assert [step["step_id"] for step in merged["steps"]] == ["find_policy", "overpayments_v3", "answer_v3"]
    assert merged["steps"][0] == _approved()["steps"][0]
    assert merged["steps"][2]["depends_on"] == ["overpayments_v3", "find_policy"]
    assert merged["steps"][2]["inputs"]["rows"]["binding"]["step_id"] == "overpayments_v3"
    assert merged["steps"][2]["inputs"]["policy"]["binding"]["step_id"] == "find_policy"
    assert merged["final_response"]["step_id"] == "answer_v3"
    # The reply is not changed, and a kept step the reply left out is still in the plan.
    assert reply["steps"][1]["step_id"] == "overpayments"
    assert [step["step_id"] for step in revision.merge({"steps": [{"step_id": "new_answer"}]})["steps"]] == [
        "find_policy", "new_answer",
    ]
    # The plan as saved keeps the turn's identity and states what it does not deliver.
    revision.merge(reply)
    final = revision.finish(_revised_plan(deliverables=_approved()["deliverables"][:1]))
    assert (final["plan_id"], final["turn_id"], final["revision"]) == ("plan-1", "turn-1", 0)
    assert final["not_delivered"] == [{
        "id": "workbook", "kind": "file", "description": "A workbook of the overpaid orders.",
    }]


def test_a_revised_plan_that_changes_a_completed_step_is_refused():
    approved = _approved()
    plan = _revised_plan(not_delivered=[{"id": "workbook"}], deliverables=approved["deliverables"][:1])
    successor.check_successor_plan(approved, plan, {"find_policy"})
    changed = deepcopy(plan)
    changed["steps"][0]["arguments"]["query"] = "a different search"
    refused = _rule(lambda: successor.check_successor_plan(approved, changed, {"find_policy"}))
    assert refused.rule == "completed_step_changed"
    assert refused.feedback["completed_steps_that_were_changed"] == ["find_policy"]
    # The planner is told it as a refused revision, by what the refusal carries.
    planner = importlib.import_module("functions_orchestration_planner")
    told = planner.plan_repair_message(refused)
    assert told.startswith("The server rejected that revision (completed_step_changed): ")
    assert '"completed_steps_that_were_changed": ["find_policy"]' in told
    missing = deepcopy(plan)
    missing["steps"] = missing["steps"][1:]
    refused = _rule(lambda: successor.check_successor_plan(approved, missing, {"find_policy"}))
    assert refused.rule == "completed_step_missing"
    # The planner's own reply cannot do either: the server puts the saved step in.
    revision = _revision()
    revision.merge({"not_delivered": ["workbook"], "steps": []})
    assert revision.check(plan)["steps"][0] == approved["steps"][0]


def test_a_revised_plan_that_silently_drops_a_deliverable_is_refused():
    approved = _approved()
    answer_only = approved["deliverables"][:1]
    refused = _rule(lambda: successor.check_successor_plan(
        approved, _revised_plan(deliverables=answer_only), {"find_policy"},
    ))
    assert refused.rule == "deliverable_dropped"
    assert refused.feedback["deliverables_left_out"] == ["workbook"]
    # Stated, it is accepted, and the reply says it was not delivered.
    stated = _revised_plan(deliverables=answer_only, not_delivered=[{
        "id": "workbook", "kind": "file", "description": "A workbook of the overpaid orders.",
    }])
    successor.check_successor_plan(approved, stated, {"find_policy"})
    deliverables = importlib.import_module("functions_orchestration_deliverables")
    notes = deliverables.delivery_notes(stated, {"find_policy": "completed", "answer_v3": "completed"})
    assert notes == (
        "Delivery notes:\n- Not delivered: A workbook of the overpaid orders. "
        "The work it depends on did not complete."
    )
    # Planned and listed as not delivered at once, or changed in kind, is refused.
    both = _revised_plan(not_delivered=[{"id": "workbook"}])
    assert _rule(lambda: successor.check_successor_plan(approved, both, {"find_policy"})).rule == "not_delivered_is_planned"
    altered = _revised_plan(deliverables=[answer_only[0], {**approved["deliverables"][1], "format": "csv"}])
    assert _rule(lambda: successor.check_successor_plan(approved, altered, {"find_policy"})).rule == "deliverable_changed"
    # What the planner lists is checked against the deliverables there are.
    revision = _revision()
    revision.merge({"not_delivered": ["invoice"], "steps": []})
    refused = _rule(lambda: revision.check(_revised_plan(deliverables=answer_only)))
    assert refused.rule == "not_delivered_unknown"
    assert refused.feedback["deliverables_of_the_approved_plan"] == ["summary", "workbook"]
    revision.merge({"not_delivered": "workbook", "steps": []})
    assert _rule(lambda: revision.check(_revised_plan(deliverables=answer_only))).rule == "not_delivered_invalid"


def test_a_revised_plan_outside_the_approved_sources_or_capabilities_is_refused():
    approved = _approved()
    stated = {"deliverables": approved["deliverables"][:1], "not_delivered": [{"id": "workbook"}]}
    answer = _revised_plan(**stated)["steps"][1]

    def plan(*steps):
        return _revised_plan(steps=[*steps, answer], **stated)

    # A source the approved plan does not name and the person did not select.
    outside = plan(_step("read_other", "document_search", role="gather", arguments={
        "query": "tolerance", "document_ids": ["doc-elsewhere"],
    }))
    refused = _rule(lambda: successor.check_successor_plan(approved, outside, {"find_policy"}))
    assert refused.rule == "source_outside_approved_plan"
    assert refused.feedback["sources_outside_the_approved_plan"] == ["doc-elsewhere"]
    # A selected source the approved plan did not read is inside the turn.
    selected = plan(_step("read_selected", "document_search", role="gather", arguments={
        "query": "tolerance", "document_ids": ["doc-selected"],
    }))
    successor.check_successor_plan(approved, selected, {"find_policy"}, selected_document_ids=["doc-selected"])
    # A capability the approved plan does not use.
    web = plan(_step("look_up", "web_search", role="gather", arguments={"query": "tolerance"}))
    refused = _rule(lambda: successor.check_successor_plan(approved, web, {"find_policy"}))
    assert refused.rule == "capability_outside_approved_plan"
    assert refused.feedback["capabilities_not_in_the_approved_plan"] == ["web_search"]
    assert refused.feedback["capabilities_the_approved_plan_uses"] == [
        "compose", "document_search", "render_file", "tabular_analyze",
    ]
    # A step that acts outside the conversation, even where the approved plan had one.
    acting = deepcopy(approved)
    acting["steps"].insert(0, _step("send", "action_invoke", role="gather", arguments={"action": "notify"}))
    again = plan(_step("send_again", "action_invoke", role="gather", arguments={"action": "notify"}))
    again["steps"].insert(0, deepcopy(acting["steps"][0]))
    refused = _rule(lambda: successor.check_successor_plan(acting, again, {"find_policy", "send"}))
    assert refused.rule == "step_needs_approval"
    assert refused.feedback["capabilities_a_new_step_may_not_use"] == ["action_invoke"]
    # Another calculation over the approved tables is inside it.
    recalculated = plan(_step("overpayments_v3", "tabular_analyze", arguments={
        "question": "Payments above their order, another way.", "document_ids": ["doc-orders", "doc-payments"],
    }, outputs=[{"kind": "records-v1", "name": "records"}]))
    successor.check_successor_plan(approved, recalculated, {"find_policy"})


def test_a_plan_no_attempt_could_reuse_or_run_is_refused():
    stated = {"deliverables": _approved()["deliverables"][:1], "not_delivered": [{"id": "workbook"}]}
    revision = _revision(reusable=lambda plan: set())
    revision.merge({"not_delivered": ["workbook"], "steps": []})
    refused = _rule(lambda: revision.check(_revised_plan(**stated)))
    assert refused.rule == "completed_results_not_reusable"
    assert refused.feedback["completed_steps_this_plan_cannot_reuse"] == ["find_policy"]
    revision = _revision(reusable=lambda plan: {"find_policy"})
    revision.merge({"not_delivered": ["workbook"], "steps": []})
    nothing = _revised_plan(steps=[], final="find_policy", **stated)
    assert _rule(lambda: revision.check(nothing)).rule == "nothing_to_run"
    assert revision.check(_revised_plan(**stated))["final_response"]["step_id"] == "answer_v3"


def test_the_plans_the_server_writes_pass_the_same_check():
    approved = _approved()
    # An answer from partial results changes only the steps that did not complete.
    partial = schema.available_information_plan(approved, step_ids={"answer", "render_workbook"})
    successor.check_successor_plan(approved, partial, {"find_policy", "overpayments"})
    # A file's content written as the reply adds one compose step and states the file.
    file_only = deepcopy(approved)
    file_only["deliverables"] = file_only["deliverables"][1:]
    file_only.pop("final_response")
    file_only["steps"] = [file_only["steps"][0], _step("content", "compose", inputs={
        "policy": {"allow_partial": False, "binding": _binding("find_policy", "prepared")},
    }, outputs=[{"kind": "structured-v1", "name": "table", "profile": "tabular_records_v1"}], arguments={
        "instruction": "Prepare the rows.", "knowledge_basis": "sources", "content_intent": "substantive",
        "response_policy": "complete_inputs",
    }), {**file_only["steps"][3], "depends_on": ["content"], "inputs": {
        "source": {"allow_partial": False, "binding": _binding("content", "table")},
    }}]
    answered = schema.completed_work_answer_plan(file_only, retained={"find_policy"})
    assert answered is not None and successor.stated_not_delivered(answered) == {"workbook"}
    successor.check_successor_plan(file_only, answered, {"find_policy"})
    recovery_source = (APP_ROOT / "functions_orchestration_recovery.py").read_text(encoding="utf-8")
    chooser = recovery_source[recovery_source.index("def _available_information_continuation_plan(record):"):]
    chooser = chooser[:chooser.index("def revision_basis(record):")]
    assert "return _checked_successor(" in chooser and "or _planner_revised_continuation_plan(record)" in chooser


def _attempt(run_id, attempt_index, retry_of=None, **failure):
    return {
        "id": run_id, "status": "failed", "attempt_index": attempt_index,
        **({"retry_of_run_id": retry_of} if retry_of else {}),
        "plan": {"steps": [
            {"step_id": "overpayments", "capability_id": "tabular_analyze"},
            {"step_id": "answer", "capability_id": "compose"},
        ]},
        "execution_steps": [
            {"step_id": "overpayments", "status": "failed", "failure": {"code": "result_invalid", **failure}},
            {"step_id": "answer", "status": "skipped", "failure": {"code": "dependency_unavailable"}},
        ],
    }


def test_one_place_chooses_who_writes_the_next_plan_and_the_limit_holds():
    loop = {progress.REACTIVE_LOOP_SETTING: True}
    revising = {**loop, progress.PLAN_REVISION_SETTING: True}
    retry = {"eligible": True, "requires_confirmation": False, "retry_step_ids": ["overpayments", "answer"]}
    revisable = {**retry, "can_revise_plan": True}
    first, second = _attempt("run-1", 1), _attempt("run-2", 2, retry_of="run-1")
    # The first failure is run again as it is, with or without the setting.
    for settings in (loop, revising):
        decision, reason = progress.automatic_continuation(first, revisable, settings)
        assert reason is None and decision["kind"] == "retry"
    # The same failure again is a stall, as before, while the setting is off.
    assert progress.automatic_continuation(second, revisable, loop, parent=first) == (None, progress.OUTCOME_STALLED)
    # With it on, the planner is asked for the plan that follows.
    decision, reason = progress.automatic_continuation(second, revisable, revising, parent=first)
    assert reason is None and decision == {
        "kind": "revise_plan", "recovery": progress.RECOVERY_REVISE_PLAN, "round": 2, "round_limit": 2,
    }
    # A step that says the same request fails the same way is revised at once.
    repeating = _attempt("run-1", 1, repeats_on_retry=True)
    decision, reason = progress.automatic_continuation(repeating, revisable, revising)
    assert reason is None and (decision["kind"], decision["round"]) == ("revise_plan", 1)
    assert progress.automatic_continuation(repeating, revisable, loop) == (None, "repeats")
    # So is an attempt the same plan may not be run again for.
    refused = {"eligible": False, "requires_confirmation": False, "retry_step_ids": ["overpayments"],
               "reason_code": "retry_would_repeat", "can_revise_plan": True}
    assert progress.automatic_continuation(first, refused, revising)[0]["kind"] == "revise_plan"
    assert progress.automatic_continuation(first, refused, loop) == (None, "not_eligible")
    # The server's own plan is taken first where it has one: it costs no model call.
    decision, _reason = progress.automatic_continuation(
        second, {**revisable, "can_use_available_information": True}, revising, parent=first,
    )
    assert (decision["kind"], decision["recovery"]) == ("available_information", progress.RECOVERY_CONTINUE_AVAILABLE)
    # A revision that was accepted and saved is the plan that follows, whatever the stall says.
    ready = {**retry, "can_use_available_information": True, "revised_plan_ready": True}
    decision, reason = progress.automatic_continuation(second, ready, revising, parent=first)
    assert reason is None and decision == {
        "kind": "available_information", "recovery": progress.RECOVERY_REVISE_PLAN, "round": 2, "round_limit": 2,
    }
    # The round limit ends the turn for every kind of successor.
    third = _attempt("run-3", 3, retry_of="run-2")
    for recovery in (revisable, ready, refused):
        assert progress.automatic_continuation(third, recovery, revising, parent=second) == (
            None, progress.OUTCOME_ROUND_LIMIT,
        )
    # A failed step that acts outside the conversation, or one that needs confirmation, is never followed.
    acting = _attempt("run-1", 1, repeats_on_retry=True)
    acting["plan"]["steps"][0]["capability_id"] = "action_invoke"
    assert progress.automatic_continuation(acting, revisable, revising) == (None, "external_effect")
    assert progress.automatic_continuation(
        repeating, {**revisable, "requires_confirmation": True}, revising,
    ) == (None, "confirmation_required")
    # Nothing is revised without the loop that makes attempts.
    assert progress.automatic_continuation(second, revisable, {progress.PLAN_REVISION_SETTING: True}, parent=first) == (
        None, "disabled",
    )


def test_the_setting_is_on_by_default_and_an_administrator_can_turn_it_off():
    settings = importlib.import_module("functions_settings")
    source = (APP_ROOT / "functions_settings.py").read_text(encoding="utf-8")
    assert "'enable_chat_orchestration_plan_revision': True," in source
    # It is not one of the settings an upgrade once turned on: no deployment holds a stored
    # off for it, and an administrator who turns it off keeps that choice.
    assert progress.PLAN_REVISION_SETTING not in settings.ORCHESTRATION_HARNESS_SETTING_KEYS
    assert progress.plan_revision_enabled({progress.PLAN_REVISION_SETTING: True}) is True
    assert progress.plan_revision_enabled({progress.PLAN_REVISION_SETTING: False}) is False
    assert progress.plan_revision_enabled({progress.PLAN_REVISION_SETTING: "true"}) is False
    assert progress.plan_revision_enabled(None) is False
    fields = (APP_ROOT / "admin_settings_fields.py").read_text(encoding="utf-8")
    field = fields[fields.index('"key": "enable_chat_orchestration_plan_revision"'):]
    field = field[:field.index('"depends_on"')]
    assert '"default": True,' in field
    pane = (APP_ROOT / "templates" / "admin" / "_panes" / "chat-orchestration.html").read_text(encoding="utf-8")
    assert 'name="enable_chat_orchestration_plan_revision"' in pane
    saved = (APP_ROOT / "route_frontend_admin_settings.py").read_text(encoding="utf-8")
    assert "form_data.get('enable_chat_orchestration_plan_revision') == 'on'" in saved


def test_the_planner_prompt_names_no_fault():
    planner = importlib.import_module("functions_orchestration_planner")
    text = planner.PLAN_REVISION_INSTRUCTIONS
    # It describes the revision input and what the server accepts back. What went wrong in
    # an attempt is data in that input, never a sentence here.
    for name in ("allocation", "status", "join", "interval", "slide", "deck", "column", "rate limit"):
        assert name not in text.lower(), name
    messages = planner.build_planner_messages({"capabilities": []}, revision_context={"failed_steps": []})
    assert text in messages[0]["content"]
    assert json.loads(messages[1]["content"])["plan_revision"] == {"failed_steps": []}
    # A first plan is asked for exactly as before.
    first = planner.build_planner_messages({"capabilities": []})
    assert text not in first[0]["content"] and "plan_revision" not in first[1]["content"]


FACTS = "The file holds 37 items."
ANSWER = "All 37 doubled amounts were prepared from the file."


def _revised_reply(compute):
    """The planner's revision: the same calculation over the column the file has."""
    return {
        "kind": "plan", "intent": "Double the amounts and say what was prepared.",
        "steps": [
            {"step_id": "facts"},
            {**compute, "title": "Double the amounts", "rationale": "The amount column is the one to add."},
            {
                "step_id": "prepare", "capability_id": "compose", "title": "Write the answer", "rationale": "",
                "arguments": {
                    "instruction": "Say what was prepared.", "knowledge_basis": "sources",
                    "tabular_requirement": {"document_ids": ["document-1"], "mode": "complete_records"},
                },
                "depends_on": ["compute", "facts"],
                "inputs": {
                    "rows": {"binding": input_binding("compute", "records"), "allow_partial": False},
                    "facts": {"binding": input_binding("facts"), "allow_partial": False},
                },
            },
        ],
        "final_response": input_binding("prepare"),
    }


def test_a_turn_whose_calculation_fails_is_answered_from_a_revised_plan(harness):
    """The whole path with the real services: the failed calculation, the revision, the reply."""
    harness.settings.update({
        "enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_plan_revision": True,
        "enable_chat_orchestration_sources_by_name": True,
    })
    seeds = {"document_ids": ["document-1"], "doc_scope": "personal"}
    with harness.native_io():
        facts = compose_step("facts")
        facts["arguments"] = {"instruction": "State what the file holds.", "knowledge_basis": "general_knowledge"}
        broken = native_step()
        # A column the file does not have: the calculation fails the same way on every try.
        broken["arguments"]["transformation_spec"]["fields"][1]["expression"] = {
            "op": "add", "left": {"source": "amount_paid"}, "right": {"source": "amount"},
        }
        harness.create(
            [facts, broken, compose_step(inputs={
                "rows": {"binding": input_binding("compute", "records"), "allow_partial": False},
                "facts": {"binding": input_binding("facts"), "allow_partial": False},
            })],
            replies=[FACTS], final_response=input_binding("prepare"), seeds=seeds, original_seeds=seeds,
        )
        execution = harness.prepare()
        execution.execute()
        parent = harness.read()
        statuses = {step["step_id"]: step["status"] for step in parent["execution_steps"]}
        assert parent["status"] == "failed"
        assert (statuses["facts"], statuses["compute"], statuses["prepare"]) == ("completed", "failed", "skipped")
        projection = harness.recovery.recovery_projection(parent)
        # The server has no plan of its own for a failed calculation: the planner may be asked.
        assert projection["can_revise_plan"] is True and "can_use_available_information" not in projection
        failing = deepcopy(parent)
        failing["execution_steps"][1]["failure"]["repeats_on_retry"] = True
        decision, reason = progress.automatic_continuation(failing, projection, harness.settings)
        assert reason is None and decision["kind"] == "revise_plan"

        steps, kept = harness.recovery.revision_basis(parent)
        assert kept == {"facts"}
        revision = successor.PlanRevision(
            parent, steps, kept, round_number=decision["round"], round_limit=decision["round_limit"],
            reusable=lambda plan: harness.recovery.successor_reused_step_ids(parent, plan),
        )
        ledger = turn_ledger.TurnLedger()
        # First the planner reaches for a search the approved plan does not have, and is
        # told so. Then it writes the calculation over the column the file has.
        outside = _revised_reply(native_step())
        outside["steps"].insert(1, {
            "step_id": "look", "capability_id": "document_search", "title": "Search the file", "rationale": "",
            "arguments": {"query": "amount", "document_ids": ["document-1"]},
        })
        outside["steps"][-1]["depends_on"].append("look")
        outside["steps"][-1]["inputs"]["found"] = {
            "binding": input_binding("look", "prepared"), "allow_partial": False,
        }
        good = _revised_reply(native_step())
        harness.replies = [json.dumps(outside), json.dumps(good), json.dumps(good)]
        planned_calls = len(harness.model_calls)
        # Asked through the function the server calls after a failed attempt: the planner's
        # context is built from the saved attempt as it is for a plan edit.
        editing = importlib.import_module("functions_orchestration_plan_editing")
        services = harness.services()
        outcome = editing.build_plan_edit_outcome(
            parent, {"action": "revise"}, "owner", harness.settings,
            identity={"user_roles": [], "user_enable_agents": False},
            conversation_context=parent["conversation_context"], conversation=harness.conversation,
            successor=revision, turn_ledger=ledger,
            result_alias_resolver=lambda current: harness.service_bindings.admitted_result_aliases(
                current, services.results,
            ),
            export_catalog=services.export_catalog(),
            composition_profiles=harness.service_bindings.composition_profiles(),
            **services.capability_request_bindings(),
        )
        assert outcome["kind"] == "plan"
        document = outcome["document"]
        planner_calls = harness.model_calls[planned_calls:]
        assert len(planner_calls) == 2, [entry.get("code") for entry in ledger.entries()]
        # The planner read how the attempt ended, and the instructions for a revision.
        asked = planner_calls[0]["messages"]
        assert harness.planner.PLAN_REVISION_INSTRUCTIONS in asked[0]["content"]
        given = json.loads(asked[1]["content"])["plan_revision"]
        assert [step["step_id"] for step in given["completed_steps"]] == ["facts"]
        # From 1.0.221 a calculation the engine stopped is an engine fault, and the planner is
        # shown the engine's observation; until then it was result_invalid with no facts.
        assert [(step["step_id"], step["failure"]["code"]) for step in given["failed_steps"]] == [
            ("compute", "engine_fault"),
        ]
        assert given["failed_steps"][0]["observation"]["code"] == "engine_fault"
        assert [step["step_id"] for step in given["steps_not_run"]] == ["prepare"]
        # The planner was told once, with the capability, that such a plan waits for the
        # person (from 1.0.3), and that was recorded in the turn's ledger. It then wrote a
        # plan inside the approved one, which runs without anyone being asked.
        corrected = planner_calls[1]["messages"][-1]["content"]
        assert "plan_adds_to_the_approved_plan" in corrected and '"document_search"' in corrected
        told = [entry for entry in ledger.entries(kind="finding")]
        assert [(entry["author"], entry["code"], entry["rule"]) for entry in told] == [
            ("planner", successor.PLAN_REVISION_CODE, "plan_adds_to_the_approved_plan"),
        ]
        assert revision.wider == {}

        plan = revision.check(document)
        assert [step["step_id"] for step in plan["steps"]] == ["facts", "compute_v2", "prepare_v2"]
        assert plan["steps"][0] == parent["plan"]["steps"][0]
        assert plan["final_response"]["step_id"] == "prepare_v2"
        assert plan["plan_id"] == parent["plan"]["plan_id"]
        harness.run_store.update_orchestration_run(
            "run-1", "owner", {"plan_revision": harness.recovery.accepted_plan_revision(plan)},
            conversation_id="conversation-1",
        )
        saved_parent = harness.read()
        projection = harness.recovery.recovery_projection(saved_parent)
        assert projection["revised_plan_ready"] is True and projection["can_use_available_information"] is True
        assert "can_revise_plan" not in projection
        decision, reason = progress.automatic_continuation(saved_parent, projection, harness.settings)
        assert reason is None
        assert (decision["kind"], decision["recovery"]) == ("available_information", progress.RECOVERY_REVISE_PLAN)
        # The approved plan of the failed attempt is not changed.
        assert saved_parent["plan"] == parent["plan"]

        authorize = lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")
        probe = copy(execution.context)
        probe.result_service = harness.services().results
        child = harness.recovery.prepare_retry(
            "run-1", "owner", {
                "conversation_id": "conversation-1", "submission_id": "revised-plan",
                "expected_version": saved_parent["recovery_version"], "use_available_information": True,
            },
            authorize=authorize, message_container=harness.messages,
            validate=lambda record: harness.recovery.validate_resume(
                record, probe, harness.settings, authorize, source_run_id=record["id"],
            ),
        )
        assert child["available_information_continuation"] is True
        assert child["retry_reused_step_ids"] == ["facts"]
        assert [step["step_id"] for step in child["plan"]["steps"]] == ["facts", "compute_v2", "prepare_v2"]
        assert "plan_revision" not in child and child["attempt_index"] == 2

        calls = len(harness.model_calls)
        harness.replies = [ANSWER]
        resumed = _claim_retry(harness, child)
        resumed.execute()
        saved = harness.recovery._owned(child["id"], "owner", "conversation-1", authorize)
        assert saved["status"] == "completed", saved.get("failure")
        finished = {step["step_id"]: step["status"] for step in saved["execution_steps"]}
        assert finished == {"facts": "completed", "compute_v2": "completed", "prepare_v2": "completed"}
        # One model call: the completed step is reused, the calculation is the engine's.
        assert len(harness.model_calls) == calls + 1
        assert saved["message"].startswith(ANSWER)

        # A saved revision that no longer matches what was accepted is not a plan to run.
        tampered = deepcopy(saved_parent)
        tampered["plan_revision"]["plan"]["steps"][0]["arguments"]["instruction"] = "Something else."
        assert harness.recovery._planner_revised_continuation_plan(tampered) is None
        resealed = deepcopy(tampered)
        resealed["plan_revision"]["plan_digest"] = harness.recovery.accepted_plan_revision(
            resealed["plan_revision"]["plan"],
        )["plan_digest"]
        assert harness.recovery._planner_revised_continuation_plan(resealed) is None
        # A revision needs the attempt it follows, and is never asked for as an edit.
        with pytest.raises(editing.PlanRevisionError):
            editing.build_plan_edit_outcome(
                parent, {"action": "revise"}, "owner", harness.settings,
                identity={"user_roles": [], "user_enable_agents": False},
                conversation_context=parent["conversation_context"], conversation=harness.conversation,
            )
        # A revision that was not accepted is asked for once and never run.
        refused = deepcopy(parent)
        refused["plan_revision"] = harness.recovery.refused_plan_revision("plan_revision_invalid", "deliverable_dropped")
        again = harness.recovery.recovery_projection(refused)
        assert "can_revise_plan" not in again and "revised_plan_ready" not in again
        assert harness.recovery._planner_revised_continuation_plan(refused) is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
