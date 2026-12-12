#!/usr/bin/env python3
# test_orchestration_gather_again.py
"""
Functional test for a turn that goes back to gather when its answer states a gap.
Version: 1.0.145
Implemented in: 0.261.555
The planner decides about the gap while the answer step waits in: 1.0.145

This test ensures that the answer check says how each satisfied requirement was met only
while the setting is on; that an attempt may hold an answer the check says could only state
what was not found only under conditions the server holds before the answer step runs; that
the planner is then asked while the answer step waits, through the same planning call and
correction as every revision; that a plan which gathers nothing new is a finding it is given
back, and its reply that no gather can fill the gap delivers the answer from the first
attempt; that its plan which gathers again holds the answer, is saved with the round it
begins, and waits for the person when it adds a capability; and that with the setting off,
an attempt nothing follows, or no way to ask the planner, the answer is delivered at once.
"""

import importlib
import json
import os
import sys
import time
from copy import copy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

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
    # A later attempt holds an answer only while it runs a round of the gap loop (from 1.0.145).
    assert admitted(attempt=2) is False
    assert progress.gather_again_decision(
        ON, [GATHER, WRITE], attempt_index=2, followed=True, gap_round={"round": 1},
    ) is None
    # Within the round limit: the attempt that would follow is past it.
    assert progress.gather_again_decision(
        ON, [GATHER, WRITE], attempt_index=3, followed=True, gap_round={"round": 2},
    ) == progress.GATHER_AGAIN_NO_ROUNDS
    # The planner decides while the answer step runs, so no step may run after it on its own.
    after = {"step_id": "after", "capability_id": "web_search", "role": "gather", "enabled": True}
    assert progress.gather_again_decision(
        ON, [GATHER, WRITE, after], attempt_index=1, followed=True, final_step_id="write",
    ) == progress.GATHER_AGAIN_STEP_AFTER_ANSWER == "step_after_answer"
    assert progress.gather_again_decision(
        ON, [GATHER, WRITE, {**after, "depends_on": ["write"]}], attempt_index=1, followed=True, final_step_id="write",
    ) is None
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


def test_a_held_answer_is_followed_by_the_planners_plan_or_by_the_same_plan_again():
    print("Testing what follows an attempt that holds an answer...")
    record = _held_record()
    assert progress.answer_held(record) is True
    assert progress.answer_held({**record, "execution_steps": record["execution_steps"][:1]}) is False
    base = {"eligible": True, "requires_confirmation": False, "retry_step_ids": ["write"]}
    # The planner decided while the answer waited, and its plan that gathers again was saved
    # with the attempt: that plan follows (from 1.0.145).
    decision, reason = progress.automatic_continuation(
        record, {**base, "revised_plan_ready": True, "can_use_available_information": True}, ON,
    )
    assert reason is None and (decision["kind"], decision["round"]) == ("available_information", 1)
    # A plan that adds a capability or a source waits for the person, as every revision does.
    assert progress.automatic_continuation(
        record, {**base, "revised_plan_ready": True, "revised_plan_needs_approval": True}, ON,
    ) == (None, progress.OUTCOME_NEEDS_APPROVAL)
    # Without that plan, the planner is not asked again after the attempt: the same plan again
    # delivers the held answer from its saved check. Before 1.0.145 it was asked here first.
    decision, reason = progress.automatic_continuation(record, {**base, "can_revise_plan": True}, ON)
    assert reason is None and decision["kind"] == "retry"
    # An attempt that failed for another reason is followed exactly as before.
    other = _held_record()
    other["execution_steps"][1]["failure"] = {"code": "provider_timeout"}
    decision, _reason = progress.automatic_continuation(other, {**base, "can_revise_plan": True}, ON)
    assert decision["kind"] == "retry"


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
    # The request's worker follows the attempt, and says so to the attempt before it runs, with
    # the planner's decision in a copy of the request's context (from 1.0.145).
    assert "followed=after is not None and reactive_loop_enabled(settings)," in route
    assert route.count("_follow_attempt(\n") == 3
    follow = route[route.index("def _follow_attempt("):route.index("def _decide_gap(")]
    assert "copy_current_request_context(decide) if has_request_context() else decide" in follow
    # Delivering a held answer makes no model call, so a spent call budget does not stop it:
    # the same plan again delivers it, in place of the planner's plan that gathers again.
    budget = route[route.index("def _automatic_continuation("):route.index("def _turn_calls_used(")]
    assert "if answer_held(record):" in budget and "'revised_plan_ready': False" in budget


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


def _admit_as_if_the_plan_gathered(monkeypatch):
    """The fixture's plan has no step that gathers; every other condition is the real one."""
    executor = importlib.import_module("functions_orchestration_executor")
    real = progress.gather_again_decision
    monkeypatch.setattr(
        executor, "gather_again_decision",
        lambda settings, steps, **facts: real(settings, [GATHER, *steps], **facts),
    )


def _planner_decider(harness, execution, replies):
    """The route's decision (``_decide_gap``), made with the harness's own services.

    The planner is asked through the same planning call, checks and correction as every
    revision, with ``replies`` as its scripted answers. A plan it writes is saved on the run
    with the round it begins.
    """
    editing = importlib.import_module("functions_orchestration_plan_editing")
    loop = importlib.import_module("functions_gap_loop")
    ledgers = importlib.import_module("functions_orchestration_turn_ledger")
    asked = []

    def decide(facts):
        asked.append(facts)
        record = harness.read()
        steps, kept = harness.recovery.revision_basis(record)
        revision = successor.PlanRevision(
            record, steps, kept, round_number=facts["round"], round_limit=progress.round_limit(harness.settings),
            reusable=lambda plan: harness.recovery.successor_reused_step_ids(record, plan),
            gap={"step_id": facts["step_id"], "gaps": facts["gaps"], "gathered": facts["gathered"]},
        )
        harness.replies = list(replies)
        services = harness.services()
        outcome = editing.build_plan_edit_outcome(
            record, {"action": "revise"}, "owner", harness.settings,
            identity={"user_roles": [], "user_enable_agents": False},
            conversation_context=record["conversation_context"], conversation=harness.conversation,
            successor=revision, turn_ledger=ledgers.ledger_of(execution.context),
            result_alias_resolver=lambda current: harness.service_bindings.admitted_result_aliases(
                current, services.results,
            ),
            export_catalog=services.export_catalog(),
            composition_profiles=harness.service_bindings.composition_profiles(),
            **services.capability_request_bindings(),
        )
        if outcome["kind"] == "cannot_be_filled":
            return loop.gap_decision("cannot_be_filled", reason=outcome["reason"])
        plan = revision.check(outcome["document"])
        harness.run_store.update_orchestration_run(
            harness.run_id, "owner", {"plan_revision": harness.recovery.accepted_plan_revision(
                plan, wider=revision.wider, gap=loop.gap_round_facts(
                    facts["round"], revision.new_gather, facts["gaps"], facts["gathered"], earlier=facts["earlier"],
                ),
            )}, conversation_id="conversation-1",
        )
        return loop.gap_decision(
            "gather", gather_step_ids=list(revision.new_gather), needs_approval=True if revision.wider else None,
        )

    decide.asked = asked
    return decide


def _revision_reply(*steps):
    """A planner reply that keeps the completed facts and writes the answer again after ``steps``."""
    reads = {"facts": {"binding": input_binding("facts"), "allow_partial": False}}
    for step in steps:
        reads[step["step_id"]] = {"binding": input_binding(step["step_id"], "evidence"), "allow_partial": False}
    return json.dumps({
        "kind": "plan", "intent": "Say what the register holds, with the 2025 figure.",
        "steps": [
            {"step_id": "facts"}, *steps,
            {**compose_step(inputs=reads), "title": "Write the answer", "rationale": "", "depends_on": sorted(reads)},
        ],
        "final_response": input_binding("prepare"),
    })


def test_a_gap_no_gather_can_fill_is_delivered_by_the_first_attempt(harness, monkeypatch):
    """The whole path with the real services: the planner decides while the answer waits."""
    print("Testing a gap the planner says no gather can fill...")
    harness.settings.update({**ON, "enable_chat_orchestration_completeness_check": True})
    _admit_as_if_the_plan_gathered(monkeypatch)
    _plan(harness)
    execution = harness.prepare()
    execution.context.failure_followed = True
    # Its first plan only writes the answer again; told so, it says no gather can fill the gap.
    planner = _planner_decider(harness, execution, [
        _revision_reply(), json.dumps({"kind": "cannot_be_filled", "reason": "sources_read_in_full"}),
    ])
    budgets = []

    def decide(facts):
        # The answer step's own budget, as the executor gives it to the step that waits.
        budgets.append(execution.context.step_budget_paused)
        time.sleep(0.05)
        return planner(facts)

    decide.asked = planner.asked
    execution.context.gap_decider = decide
    execution.execute()
    saved = harness.read()
    # The step's budget stopped for the time the planner took, and the run's deadline did not
    # (from 1.0.145). The executor clears it once the step ends.
    [paused] = budgets
    assert isinstance(paused, list) and paused[0] >= 0.05
    assert execution.context.step_budget_paused is None
    rows = {step["step_id"]: step for step in saved["execution_steps"]}
    # Delivered by the first attempt, with the gap stated: nothing is held and nothing follows.
    assert saved["status"] == "completed", saved.get("failure")
    assert saved["message"].startswith(ANSWER)
    report = rows["prepare"]["task_completeness"]
    assert (report["gather_again"], report["gather_again_skipped"]) == ("delivered", "cannot_be_filled")
    assert report["gap_decision"] == {"outcome": "cannot_be_filled", "round": 1, "reason": "sources_read_in_full"}
    assert [item["met_by"] for item in report["requirements"]] == ["stated_gap"]
    # The planner was asked once, with the gap; it was called twice: the plan, then the reply.
    [facts] = decide.asked
    assert facts["step_id"] == "prepare" and [gap["id"] for gap in facts["gaps"]] == ["figure"]
    assert len(harness.model_calls) == 5
    ledger = importlib.import_module("functions_orchestration_turn_ledger").ledger_of(execution.context)
    [finding] = [entry for entry in ledger.entries(kind="finding") if entry.get("author") == "planner"]
    assert (finding["rule"], finding["outcome"]) == ("no_new_gather_step", "asked_again")
    [ended] = [entry for entry in ledger.entries(kind="ended") if entry.get("author") == "planner"]
    assert (ended["outcome"], ended["rule"]) == ("cannot_be_filled", "sources_read_in_full")
    assert "plan_revision" not in saved
    projection = harness.recovery.recovery_projection(saved)
    assert progress.automatic_continuation(saved, projection, harness.settings) == (None, "not_failed")


BETTER = "Three sites are listed, and the 2025 figure is 41."


def test_a_plan_that_gathers_again_holds_the_answer_for_the_round_it_begins(harness, monkeypatch):
    """The other branch with the real services: held, the planner's plan saved with its round."""
    print("Testing a held answer that a plan which gathers again follows...")
    harness.settings.update({**ON, "enable_chat_orchestration_completeness_check": True})
    _admit_as_if_the_plan_gathered(monkeypatch)
    _plan(harness)
    execution = harness.prepare()
    execution.context.failure_followed = True
    look = {
        "step_id": "look", "capability_id": "document_search", "title": "Find the 2025 figure",
        "rationale": "The register does not give it.", "arguments": {"query": "register 2025 figure"},
    }
    # Told once that the search is outside the approved plan, it keeps it: the plan waits for
    # the person, as every revision that widens the approved plan does.
    decide = execution.context.gap_decider = _planner_decider(
        harness, execution, [_revision_reply(look), _revision_reply(look)],
    )
    execution.execute()
    parent = harness.read()
    rows = {step["step_id"]: step for step in parent["execution_steps"]}
    ledger = importlib.import_module("functions_orchestration_turn_ledger").ledger_of(execution.context)
    assert parent["status"] == "failed", rows["prepare"].get("task_completeness")
    assert rows["facts"]["status"] == "completed"
    assert (rows["prepare"]["status"], rows["prepare"]["failure"]["code"]) == ("failed", "answer_states_gap")
    report = rows["prepare"]["task_completeness"]
    assert report["gather_again"] == "held"
    assert report["gap_decision"] == {"outcome": "gather", "round": 1, "gather_step_count": 1, "needs_approval": True}
    # The plan is saved with the attempt, with the round it begins.
    revision = parent["plan_revision"]
    assert revision["status"] == "accepted"
    assert [step["step_id"] for step in revision["plan"]["steps"]] == ["facts", "look", "prepare_v2"]
    assert revision["gap"] == {
        "round": 1, "gather_step_ids": ["look"], "gap_ids": ["figure"], "anchors": {}, "evidence": {}, "seen": [],
    }
    assert len(decide.asked) == 1 and len(harness.model_calls) == 5
    [finding] = [entry for entry in ledger.entries(kind="finding") if entry.get("author") == "planner"]
    assert finding["rule"] == "plan_adds_to_the_approved_plan"
    # It searches the web, which the approved plan did not: it waits for the person.
    projection = harness.recovery.recovery_projection(parent)
    assert projection["revised_plan_ready"] is True and projection["revised_plan_needs_approval"] is True
    assert progress.automatic_continuation(parent, projection, harness.settings) == (
        None, progress.OUTCOME_NEEDS_APPROVAL,
    )

    # Once the person runs it, the attempt carries the round.
    authorize = lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")
    probe = copy(execution.context)
    probe.result_service = harness.services().results
    child = harness.recovery.prepare_retry(
        "run-1", "owner", {
            "conversation_id": "conversation-1", "submission_id": "gather-again",
            "expected_version": parent["recovery_version"], "use_available_information": True,
        },
        authorize=authorize, message_container=harness.messages,
        validate=lambda record: harness.recovery.validate_resume(
            record, probe, harness.settings, authorize, source_run_id=record["id"],
        ),
    )
    assert child["attempt_index"] == 2 and child["retry_reused_step_ids"] == ["facts"]
    assert child["gap_round"] == revision["gap"] and "plan_revision" not in child
    assert progress.gather_again_decision(
        harness.settings, child["plan"]["steps"], attempt_index=2, followed=True,
        final_step_id=child["plan"]["final_response"]["step_id"], gap_round=child["gap_round"],
    ) is None


@pytest.mark.parametrize("case", ["setting_off", "not_followed", "answered", "no_decider"])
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
    report = next(step for step in saved["execution_steps"] if step["step_id"] == "prepare")["task_completeness"]
    # Why it was not held, in the server's code for it. With no way to ask the planner, the
    # attempt delivers its answer (from 1.0.145).
    assert report.get("gather_again_skipped") == {
        "setting_off": None, "not_followed": "not_followed", "answered": None, "no_decider": "decision_unavailable",
    }[case]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
