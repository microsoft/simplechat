#!/usr/bin/env python3
# test_orchestration_gather_again.py
"""
Functional test for a turn that goes back to gather when its answer states a gap.
Version: 1.0.132
Implemented in: 0.261.555

This test ensures that the answer check says how each satisfied requirement was met only
while the setting is on; that an answer the check says could only state what was not found
is held on the turn's first attempt, under conditions the server holds before the answer
step runs; that the planner is then asked first, and is given the requirement and the
check's reason; that when no plan that gathers more is accepted the same plan again
delivers the held answer from its saved check without a model call; and that with the
setting off nothing changes.
"""

import importlib
import json
import os
import sys
from copy import copy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_deliverables import _claim_retry  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

completeness = importlib.import_module("functions_task_completeness")
progress = importlib.import_module("functions_orchestration_progress")
successor = importlib.import_module("functions_orchestration_plan_successor")

ON = {
    "enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_plan_revision": True,
    "enable_chat_orchestration_gather_again": True,
}
FACTS = "The register lists three sites and gives no figure for 2025."
ANSWER = "Three sites are listed. The register does not give the 2025 figure."
GATHER = {"step_id": "look", "capability_id": "web_search", "role": "gather", "enabled": True}
WRITE = {"step_id": "write", "capability_id": "compose", "role": "reason", "enabled": True}


def _judgment(status="satisfied", met_by=None, quote="Three sites are listed.", gap_kind=None):
    value = {"status": status, "reason": "The answer says the figure is not in the register.",
             "evidence_refs": [], "answer_quote": quote if status == "satisfied" else "", "aspect": "content"}
    if met_by is not None:
        value["met_by"] = met_by
        # What would fill a stated gap (from 1.0.132); empty for any other met_by.
        value["gap_kind"] = gap_kind if gap_kind is not None else (
            "information_missing" if met_by == "stated_gap" else ""
        )
    return value


def _check(reply, policy):
    """One check of ANSWER with a scripted checker. Returns the state and what was sent."""
    sent = []

    def invoke(messages, stage, response_format=None):
        sent.append({"messages": messages, "stage": stage, "response_format": response_format})
        return json.dumps(reply)

    _answer, state = completeness.check_and_correct(
        ANSWER, instruction={"instruction": "Say what the register holds."},
        contract={"outputs": [{"name": "answer", "kind": "markdown-v1"}]}, evidence={},
        policy=policy, invoke=invoke, validate=lambda candidate: [],
    )
    return state, sent


def test_the_check_says_how_a_requirement_was_met_only_while_the_setting_is_on():
    print("Testing the answer check's statement of how a requirement was met...")
    off = completeness.completeness_policy({}, "chat_orchestration")
    on = completeness.completeness_policy({"enable_chat_orchestration_gather_again": True}, "chat_orchestration")
    assert completeness.STATED_GAPS_POLICY_KEY not in off and on[completeness.STATED_GAPS_POLICY_KEY] is True
    # A workflow's check is never asked: nothing follows a workflow step this way.
    assert completeness.STATED_GAPS_POLICY_KEY not in completeness.completeness_policy(
        {"enable_chat_orchestration_gather_again": True}, "workflow",
    )
    for value in ("true", 1, None):
        assert completeness.STATED_GAPS_POLICY_KEY not in completeness.completeness_policy(
            {"enable_chat_orchestration_gather_again": value}, "chat_orchestration",
        )

    item = {"id": "r1", "requirement": "Give the 2025 figure.", **_judgment(met_by="stated_gap")}
    state, sent = _check({"requirements": [item]}, on)
    assert state["status"] == "complete" and state["requirements"][0]["met_by"] == "stated_gap"
    assert completeness.stated_gap_requirements(state) == [{
        "id": "r1", "requirement": "Give the 2025 figure.",
        "reason": "The answer says the figure is not in the register.",
        "gap_kinds": ["information_missing"], "gap_deliverables": [],
    }]
    schema = sent[0]["response_format"]["json_schema"]["schema"]["properties"]["requirements"]["items"]
    assert schema["properties"]["met_by"]["enum"] == ["answer", "stated_gap", "not_met"]
    assert "met_by" in schema["required"]
    # What would fill a stated gap is the check's own typed field (from 1.0.132).
    assert schema["properties"]["gap_kind"]["enum"] == [
        "", "deliverable_missing", "information_missing", "person_only",
    ]
    assert "gap_kind" in schema["required"]
    assert completeness.public_completeness_report(state)["requirements"][0]["gap_kinds"] == ["information_missing"]
    person, _sent = _check({"requirements": [{**item, "gap_kind": "person_only"}]}, on)
    assert completeness.stated_gap_requirements(person)[0]["gap_kinds"] == ["person_only"]
    # A stated gap without what would fill it is not a report; any other judgment keeps none.
    unkinded, _sent = _check({"requirements": [{**item, "gap_kind": ""}]}, on)
    assert unkinded["status"] == "verification_unavailable"
    assert unkinded["reason_code"] == "completeness_report_invalid"
    assert completeness.STATED_GAPS_CHECK_POLICY in sent[0]["messages"][0]["content"]
    assert completeness.public_completeness_report(state)["requirements"][0]["met_by"] == "stated_gap"

    # An answer that provides what was asked is not a stated gap.
    answered, _sent = _check({"requirements": [{**item, "met_by": "answer"}]}, on)
    assert answered["status"] == "complete" and completeness.stated_gap_requirements(answered) == []
    assert "gap_kinds" not in answered["requirements"][0] and "gap_kind" not in answered["requirements"][0]
    # A requirement that is not satisfied is never one: whatever the reply wrote is replaced.
    unmet = {**item, **_judgment("missing", met_by="stated_gap")}
    missing, _sent = _check({"requirements": [unmet]}, {**on, "max_corrections": 0})
    assert missing["status"] == "incomplete" and missing["requirements"][0]["met_by"] == "not_met"
    assert completeness.stated_gap_requirements(missing) == []
    # Satisfied and not met at once contradicts itself, and a reply without the field is not a report.
    for broken in ({**item, "met_by": "not_met"}, {key: value for key, value in item.items() if key != "met_by"}):
        refused, _sent = _check({"requirements": [broken]}, on)
        assert refused["status"] == "verification_unavailable"
        assert refused["reason_code"] == "completeness_report_invalid"

    # Off, the check is exactly what it was: no field in the schema, no sentence in the policy,
    # and a reply that carries the field is refused as before.
    plain = {key: value for key, value in item.items() if key not in ("met_by", "gap_kind")}
    state, sent = _check({"requirements": [plain]}, off)
    schema = sent[0]["response_format"]["json_schema"]["schema"]["properties"]["requirements"]["items"]
    assert state["status"] == "complete" and "met_by" not in schema["properties"]
    assert sent[0]["messages"][0]["content"] == completeness.CHECK_POLICY
    assert "met_by" not in state["requirements"][0] and completeness.stated_gap_requirements(state) == []
    assert "met_by" not in completeness.public_completeness_report(state)["requirements"][0]
    refused, _sent = _check({"requirements": [item]}, off)
    assert refused["reason_code"] == "completeness_report_invalid"


def test_an_answer_is_held_only_under_conditions_the_server_holds():
    print("Testing when an attempt may hold an answer that states a gap...")
    admitted = lambda settings=ON, steps=(GATHER, WRITE), attempt=1, followed=True: progress.gather_again_decision(
        settings, list(steps), attempt_index=attempt, followed=followed,
    ) is None
    assert admitted() is True
    # Each setting it needs, and each of them alone, leaves it off.
    for name in ON:
        assert admitted({**ON, name: False}) is False
        assert admitted({name: True}) is False
    assert admitted({**ON, "chat_orchestration_max_recovery_rounds": 0}) is False
    # The planner is asked once per turn: never on an attempt after the first.
    assert admitted(attempt=2) is False
    # An attempt nothing follows delivers its answer as it always did.
    assert admitted(followed=False) is False and admitted(followed=None) is False
    # A plan with nothing that gathers has nothing to gather again with.
    assert admitted(steps=(WRITE,)) is False
    assert admitted(steps=({**GATHER, "enabled": False}, WRITE)) is False
    # A plan with a step that acts outside the conversation is never held.
    for capability_id in sorted(progress.external_effect_capability_ids() | progress.approval_floor_capability_ids()):
        acting = {"step_id": "act", "capability_id": capability_id, "role": "reason", "enabled": True}
        assert admitted(steps=(GATHER, WRITE, acting)) is False, capability_id
        assert admitted(steps=(GATHER, WRITE, {**acting, "enabled": False})) is True

    context = type("Context", (), {"gather_again_admitted": True, "completeness_final_step": "write"})()
    assert progress.answer_is_held(context, WRITE) is True
    # Only the step that writes the turn's answer, and only when the attempt was admitted.
    assert progress.answer_is_held(context, {**WRITE, "step_id": "notes"}) is False
    context.gather_again_admitted = False
    assert progress.answer_is_held(context, WRITE) is False
    assert progress.answer_is_held(object(), WRITE) is False


def _held_record(**updates):
    failure = {"code": progress.ANSWER_STATES_GAP_CODE, "message": "held"}
    return {
        "id": "run-1", "status": "failed", "attempt_index": 1, "failure": failure,
        "plan": {"steps": [GATHER, WRITE]},
        "execution_steps": [
            {"step_id": "look", "capability_id": "web_search", "status": "completed"},
            {"step_id": "write", "capability_id": "compose", "status": "failed", "failure": failure},
        ],
        **updates,
    }


def test_the_planner_is_asked_first_and_the_held_answer_is_delivered_otherwise():
    print("Testing who writes the attempt that follows a held answer...")
    record = _held_record()
    assert progress.answer_held(record) is True
    assert progress.answer_held({**record, "execution_steps": record["execution_steps"][:1]}) is False
    base = {"eligible": True, "requires_confirmation": False, "retry_step_ids": ["write"]}
    # The planner has not been asked: it is, before the same plan is run again.
    decision, reason = progress.automatic_continuation(record, {**base, "can_revise_plan": True}, ON)
    assert reason is None and (decision["kind"], decision["round"]) == ("revise_plan", 1)
    # It was asked and no plan was accepted: the same plan again, which delivers the answer.
    decision, reason = progress.automatic_continuation(record, base, ON)
    assert reason is None and decision["kind"] == "retry"
    # Its plan was accepted: that plan follows.
    decision, reason = progress.automatic_continuation(
        record, {**base, "revised_plan_ready": True, "can_use_available_information": True}, ON,
    )
    assert reason is None and decision["kind"] == "available_information"
    # An attempt that failed for another reason is followed exactly as before.
    other = _held_record()
    other["execution_steps"][1]["failure"] = {"code": "provider_timeout"}
    decision, _reason = progress.automatic_continuation(other, {**base, "can_revise_plan": True}, ON)
    assert decision["kind"] == "retry"

    # The planner is given the failure and, with it, what the check found.
    revision = successor.PlanRevision(
        record, record["execution_steps"], {"look"},
        findings={"write": {"author": "planner", "code": progress.ANSWER_STATES_GAP_CODE, "detail": {
            "the_answer_met_these_only_by_stating_what_was_not_found": [
                {"requirement": "Give the 2025 figure.", "what_the_check_found": "Not in the register."},
            ],
        }}},
    )
    given = revision.context()
    assert [step["step_id"] for step in given["completed_steps"]] == ["look"]
    held = given["failed_steps"][0]
    assert (held["step_id"], held["failure"]["code"]) == ("write", progress.ANSWER_STATES_GAP_CODE)
    assert "Another search or read may find it" in held["failure"]["message"]
    assert held["finding"]["detail"]["the_answer_met_these_only_by_stating_what_was_not_found"][0][
        "requirement"
    ] == "Give the 2025 figure."


def test_the_setting_is_on_by_default_and_an_administrator_can_turn_it_off():
    print("Testing the gather-again setting...")
    source = (APP_ROOT / "functions_settings.py").read_text(encoding="utf-8")
    assert "'enable_chat_orchestration_gather_again': True," in source
    fields = (APP_ROOT / "admin_settings_fields.py").read_text(encoding="utf-8")
    field = fields[fields.index('"key": "enable_chat_orchestration_gather_again"'):]
    field = field[:field.index('"depends_on"')]
    assert '"default": True,' in field
    pane = (APP_ROOT / "templates" / "admin" / "_panes" / "chat-orchestration.html").read_text(encoding="utf-8")
    assert 'name="enable_chat_orchestration_gather_again"' in pane
    saved = (APP_ROOT / "route_frontend_admin_settings.py").read_text(encoding="utf-8")
    assert "form_data.get('enable_chat_orchestration_gather_again') == 'on'" in saved
    assert progress.gather_again_enabled(ON) is True and progress.gather_again_enabled(None) is False
    route = (APP_ROOT / "route_backend_orchestration.py").read_text(encoding="utf-8")
    # The request's worker follows the attempt, and says so to the attempt before it runs.
    assert "execution.context.failure_followed = after is not None and reactive_loop_enabled(settings)" in route
    # Delivering a held answer makes no model call, so a spent call budget does not stop it.
    budget = route[route.index("def _automatic_continuation("):route.index("def _turn_calls_used(")]
    assert "if answer_held(record):" in budget and "'can_revise_plan': False" in budget
    # The planner is given the requirement and the check's reason, from the saved run.
    findings = route[route.index("def _step_findings("):route.index("def _revise_failed_plan(")]
    assert "item.get('met_by') == 'stated_gap'" in findings


def _check_reply(met_by):
    return json.dumps({"requirements": [{
        "id": "figure", "requirement": "Give the 2025 figure.", "status": "satisfied",
        "reason": "The answer says the register does not give the figure.", "evidence_refs": [],
        "answer_quote": "Three sites are listed.", "met_by": met_by, "aspect": "content",
        "gap_kind": "information_missing" if met_by == "stated_gap" else "",
    }]})


def _plan(harness):
    facts = compose_step("facts")
    facts["arguments"] = {
        "instruction": "State what the register holds.", "knowledge_basis": "general_knowledge",
        "semantic_review": "off",
    }
    return harness.create(
        [facts, compose_step(inputs={"facts": {"binding": input_binding("facts"), "allow_partial": False}})],
        replies=[FACTS, ANSWER, _check_reply("stated_gap")], final_response=input_binding("prepare"),
    )


def _admit_as_if_the_plan_gathered(monkeypatch, *, unused=("deep_research",)):
    """The fixture's plan has no step that gathers; every other condition is the real one.

    From 1.0.132 an answer that states a gap a source could fill is held only while there is
    something the plan did not read. The fixture's plan reads no page of the web, and the turn
    may use the web capabilities ``unused``; with none there is nothing new to gather.
    """
    executor = importlib.import_module("functions_orchestration_executor")
    real = progress.gather_again_decision
    monkeypatch.setattr(
        executor, "gather_again_decision",
        lambda settings, steps, **facts: real(settings, [*steps, GATHER], **facts),
    )
    real_new = progress.gather_again_new
    monkeypatch.setattr(
        executor, "gather_again_new",
        lambda steps, **facts: real_new(steps, **{**facts, "available_capability_ids": list(unused)}),
    )


def test_a_held_answer_is_delivered_as_it_stands_when_no_plan_gathers_more(harness, monkeypatch):
    """The whole path with the real services: held, the planner has no plan, delivered."""
    print("Testing a held answer from the first attempt to its delivery...")
    harness.settings.update({**ON, "enable_chat_orchestration_completeness_check": True})
    _admit_as_if_the_plan_gathered(monkeypatch)
    _plan(harness)
    execution = harness.prepare()
    execution.context.failure_followed = True
    execution.execute()
    parent = harness.read()
    rows = {step["step_id"]: step for step in parent["execution_steps"]}
    assert parent["status"] == "failed", parent.get("failure")
    assert rows["facts"]["status"] == "completed"
    assert (rows["prepare"]["status"], rows["prepare"]["failure"]["code"]) == ("failed", "answer_states_gap")
    # The run keeps what the check found, which is what the planner is given.
    report = rows["prepare"]["task_completeness"]
    assert report["status"] == "complete" and report["preparation_status"] == "prepared"
    assert [item["met_by"] for item in report["requirements"]] == ["stated_gap"]
    assert len(harness.model_calls) == 3

    projection = harness.recovery.recovery_projection(parent)
    assert projection["eligible"] is True and projection["can_revise_plan"] is True
    assert projection["retry_scope"] == "check" and "can_use_available_information" not in projection
    decision, reason = progress.automatic_continuation(parent, projection, harness.settings)
    assert reason is None and decision["kind"] == "revise_plan"
    steps, kept = harness.recovery.revision_basis(parent)
    assert kept == {"facts"}

    # The planner was asked and no plan was accepted.
    harness.run_store.update_orchestration_run(
        "run-1", "owner", {"plan_revision": harness.recovery.refused_plan_revision("revision_failed")},
        conversation_id="conversation-1",
    )
    refused = harness.read()
    projection = harness.recovery.recovery_projection(refused)
    assert "can_revise_plan" not in projection and projection["eligible"] is True
    decision, reason = progress.automatic_continuation(refused, projection, harness.settings)
    assert reason is None and decision["kind"] == "retry"

    authorize = lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")
    probe = copy(execution.context)
    probe.result_service = harness.services().results
    child = harness.recovery.prepare_retry(
        "run-1", "owner", {
            "conversation_id": "conversation-1", "submission_id": "deliver-held",
            "expected_version": refused["recovery_version"],
        },
        authorize=authorize, message_container=harness.messages,
        validate=lambda record: harness.recovery.validate_resume(
            record, probe, harness.settings, authorize, source_run_id=record["id"],
        ),
    )
    assert child["attempt_index"] == 2 and child["retry_scope"] == "check"
    assert child["retry_reused_step_ids"] == ["facts"]

    harness.replies = []
    resumed = _claim_retry(harness, child)
    resumed.context.failure_followed = True
    resumed.execute()
    saved = harness.recovery._owned(child["id"], "owner", "conversation-1", authorize)
    assert saved["status"] == "completed", saved.get("failure")
    # The held answer, from its saved check: no model was called and it is not held again.
    assert len(harness.model_calls) == 3
    assert saved["message"].startswith(ANSWER)
    assert {step["step_id"]: step["status"] for step in saved["execution_steps"]} == {
        "facts": "completed", "prepare": "completed",
    }


BETTER = "Three sites are listed, and the 2025 figure is 41."


def test_a_plan_that_gathers_more_replaces_the_held_answer_and_is_asked_for_once(harness, monkeypatch):
    """The other branch with the real services: held, the planner's plan accepted, answered."""
    print("Testing a held answer that a revised plan replaces...")
    harness.settings.update({**ON, "enable_chat_orchestration_completeness_check": True})
    _admit_as_if_the_plan_gathered(monkeypatch)
    _plan(harness)
    execution = harness.prepare()
    execution.context.failure_followed = True
    execution.execute()
    parent = harness.read()
    projection = harness.recovery.recovery_projection(parent)
    decision, _reason = progress.automatic_continuation(parent, projection, harness.settings)
    steps, kept = harness.recovery.revision_basis(parent)
    revision = successor.PlanRevision(
        parent, steps, kept, round_number=decision["round"], round_limit=decision["round_limit"],
        reusable=lambda plan: harness.recovery.successor_reused_step_ids(parent, plan),
    )
    more = compose_step("more")
    more["arguments"] = {
        "instruction": "State the 2025 figure.", "knowledge_basis": "general_knowledge", "semantic_review": "off",
    }
    answer = compose_step(inputs={
        "facts": {"binding": input_binding("facts"), "allow_partial": False},
        "more": {"binding": input_binding("more"), "allow_partial": False},
    })
    harness.replies = [json.dumps({
        "kind": "plan", "intent": "Say what the register holds, with the 2025 figure.",
        "steps": [
            {"step_id": "facts"},
            {**more, "title": "Find the figure", "rationale": "The answer could not give it."},
            {**answer, "title": "Write the answer", "rationale": "", "depends_on": ["facts", "more"]},
        ],
        "final_response": input_binding("prepare"),
    })]
    editing = importlib.import_module("functions_orchestration_plan_editing")
    services = harness.services()
    outcome = editing.build_plan_edit_outcome(
        parent, {"action": "revise"}, "owner", harness.settings,
        identity={"user_roles": [], "user_enable_agents": False},
        conversation_context=parent["conversation_context"], conversation=harness.conversation,
        successor=revision, turn_ledger=importlib.import_module("functions_orchestration_turn_ledger").TurnLedger(),
        result_alias_resolver=lambda current: harness.service_bindings.admitted_result_aliases(
            current, services.results,
        ),
        export_catalog=services.export_catalog(),
        composition_profiles=harness.service_bindings.composition_profiles(),
        **services.capability_request_bindings(),
    )
    plan = revision.check(outcome["document"])
    # The completed step is kept; the answer step runs again under an ID of its own.
    assert [step["step_id"] for step in plan["steps"]] == ["facts", "more", "prepare_v2"]
    assert plan["final_response"]["step_id"] == "prepare_v2"
    harness.run_store.update_orchestration_run(
        "run-1", "owner", {"plan_revision": harness.recovery.accepted_plan_revision(plan)},
        conversation_id="conversation-1",
    )
    saved_parent = harness.read()
    projection = harness.recovery.recovery_projection(saved_parent)
    assert projection["revised_plan_ready"] is True
    decision, reason = progress.automatic_continuation(saved_parent, projection, harness.settings)
    assert reason is None and decision["kind"] == "available_information"

    authorize = lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")
    probe = copy(execution.context)
    probe.result_service = harness.services().results
    child = harness.recovery.prepare_retry(
        "run-1", "owner", {
            "conversation_id": "conversation-1", "submission_id": "gather-more",
            "expected_version": saved_parent["recovery_version"], "use_available_information": True,
        },
        authorize=authorize, message_container=harness.messages,
        validate=lambda record: harness.recovery.validate_resume(
            record, probe, harness.settings, authorize, source_run_id=record["id"],
        ),
    )
    assert child["retry_reused_step_ids"] == ["facts"] and child["attempt_index"] == 2
    calls = len(harness.model_calls)
    # The new answer's check says it states a gap as well. The planner was asked once for
    # this turn, so the second attempt delivers its answer.
    # A plan written to follow an attempt is checked against the application's own three
    # obligations, so this reply is keyed by them.
    judged = lambda met_by: {
        "status": "satisfied", "reason": "Checked against the gathered text.", "evidence_refs": [],
        "answer_quote": "Three sites are listed", "met_by": met_by, "aspect": "content",
        "gap_kind": "information_missing" if met_by == "stated_gap" else "",
    }
    harness.replies = ["The 2025 figure is 41.", BETTER, json.dumps({"requirements": {
        "requested_content": judged("stated_gap"), "supported_claims": judged("answer"),
        "information_limits": judged("answer"),
    }})]
    resumed = _claim_retry(harness, child)
    resumed.context.failure_followed = True
    resumed.execute()
    saved = harness.recovery._owned(child["id"], "owner", "conversation-1", authorize)
    assert saved["status"] == "completed", saved.get("failure")
    assert saved["message"].startswith(BETTER) and len(harness.model_calls) == calls + 3
    assert {step["step_id"]: step["status"] for step in saved["execution_steps"]} == {
        "facts": "completed", "more": "completed", "prepare_v2": "completed",
    }


@pytest.mark.parametrize("case", ["setting_off", "not_followed", "answered"])
def test_an_answer_is_delivered_at_once_when_nothing_holds_it(harness, monkeypatch, case):
    print(f"Testing an answer that is not held ({case})...")
    harness.settings.update({**ON, "enable_chat_orchestration_completeness_check": True})
    if case == "setting_off":
        harness.settings["enable_chat_orchestration_gather_again"] = False
    _admit_as_if_the_plan_gathered(monkeypatch)
    _plan(harness)
    if case == "setting_off":
        # The check is not asked how a requirement was met, and its reply has no such field.
        plain = json.loads(_check_reply("stated_gap"))
        del plain["requirements"][0]["met_by"]
        del plain["requirements"][0]["gap_kind"]
        harness.replies[-1] = json.dumps(plain)
    if case == "answered":
        harness.replies[-1] = _check_reply("answer")
    execution = harness.prepare()
    execution.context.failure_followed = case != "not_followed"
    execution.execute()
    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert saved["message"].startswith(ANSWER)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
