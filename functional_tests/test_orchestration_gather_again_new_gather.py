#!/usr/bin/env python3
# test_orchestration_gather_again_new_gather.py
"""
Functional test for gathering again for a gap a held answer states, the recorded decision, and
pages of the public web in the answer check (run 19).
Version: 1.0.145
Implemented in: 1.0.96
The planner decides about the gap, and another query is new, in: 1.0.145

This test ensures that a plan the planner gives for a gap an answer states is accepted only
when it runs a step of role gather that is not a completed step again, whatever its step ID,
and that a plan which only writes the answer again is a finding the planner is given back
(``no_new_gather_step``) with the replies it may give instead; that another query of a source
already read is new; that the route's decision saves an accepted plan with the round it
begins, and delivers the answer with its own code otherwise (``cannot_be_filled``,
``no_plan_accepted``, ``turn_call_budget``, ``decision_unavailable``); that each condition that
keeps an attempt from holding its answer has its own code on the step's report and in the
turn's ledger; and that a claim a page of the public web supports or contradicts stands on
that page only when the page states it of what the claim names, or another piece links the
two (OWEB-06).
"""
import importlib
import json
import os
import sys
from copy import deepcopy
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)

ON = {
    "enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_plan_revision": True,
    "enable_chat_orchestration_gather_again": True,
}


def _binding(step_id, output_name="answer"):
    return {"existing_result": None, "output_name": output_name, "step_id": step_id,
            "version": "orchestration-input-binding-v1"}


def _step(step_id, capability_id, *, role="reason", arguments=None, inputs=None, enabled=True):
    return {
        "step_id": step_id, "capability_id": capability_id, "title": step_id, "rationale": "",
        "role": role, "enabled": enabled, "optional": False, "status": "pending", "estimated_cost": "low",
        "depends_on": sorted({value["binding"]["step_id"] for value in (inputs or {}).values()}),
        "inputs": inputs or {}, "outputs": [{"kind": "markdown-v1", "name": "answer"}],
        "arguments": arguments or {},
    }


READ = _step("read_plan", "document_search", role="gather", arguments={
    "query": "exercise area", "document_ids": ["doc-plan"],
})
LOOK = _step("look", "web_search", role="gather", arguments={"query": "Friday forecast"})


def _write(step_id="write", *, reads=("read_plan", "look")):
    return _step(step_id, "compose", inputs={
        name: {"allow_partial": False, "binding": _binding(name)} for name in reads
    }, arguments={"instruction": "Give the Friday forecast for the exercise area.", "knowledge_basis": "sources"})


def _approved():
    return {
        "kind": "plan", "planner_contract_version": 2, "plan_id": "plan-1", "run_id": "run-1", "revision": 0,
        "conversation_id": "conversation-1", "user_id": "owner", "turn_id": "turn-1", "deliverables": [],
        "steps": [READ, LOOK, _write()], "final_response": _binding("write"),
    }


# The gap the answer states, and what each gather step returned, as the answer step gives them.
GAPS = [{
    "id": "forecast", "requirement": "Give the Friday forecast for the exercise area.",
    "reason": "No page names the exercise area.", "gap_kinds": ["information_missing"],
}]
GATHERED = {"look": {"sources": 2, "keys": ["a" * 64, "b" * 64]}, "read_plan": {"sources": 1, "keys": ["c" * 64]}}
GAP = {"step_id": "write", "gaps": GAPS, "gathered": GATHERED}
REASONS = ["sources_read_in_full", "not_in_reachable_sources", "needs_the_person"]


def _record(*, waiting=True):
    """The first attempt while its answer step waits for the decision: both reads completed."""
    return {
        "id": "run-1", "conversation_id": "conversation-1", "turn_id": "turn-1",
        "status": "running" if waiting else "failed", "attempt_index": 1,
        "seeds": {"document_ids": ["doc-plan", "doc-brief"]}, "plan": _approved(),
        "execution_steps": [
            {"step_id": "read_plan", "capability_id": "document_search", "status": "completed"},
            {"step_id": "look", "capability_id": "web_search", "status": "completed"},
            {"step_id": "write", "capability_id": "compose", "status": "running"} if waiting else
            {"step_id": "write", "capability_id": "compose", "status": "failed", "failure": {"code": "step_failed"}},
        ],
    }


def _plan(*steps, final="write_v2"):
    plan = _approved()
    plan["steps"] = [READ, LOOK, *steps]
    plan["final_response"] = _binding(final)
    return plan


# Only the answer, written again: what 11 of 13 revisions after a held answer were in run 19.
ANSWER_AGAIN = _plan(_write("write_v2"))
# A completed read written again under a step ID of its own reads what was read before.
SAME_READ_AGAIN = _plan(
    {**LOOK, "step_id": "look_v2"}, _write("write_v2", reads=("read_plan", "look_v2")),
)
# A read the attempt did not make, of what it did not read: the selected document it left unread.
NEW_READ = _plan(
    _step("read_brief", "document_search", role="gather", arguments={
        "query": "exercise area", "document_ids": ["doc-brief"],
    }),
    _write("write_v2", reads=("read_plan", "look", "read_brief")),
)
# Another search with a capability the attempt used. From 1.0.132 to 1.0.144 it was refused as
# reading nothing new (``gather_reads_nothing_new``); a new query is new (from 1.0.145).
NEW_QUERY = _plan(
    _step("look_v2", "web_search", role="gather", arguments={"query": "Friday forecast for the range north of the depot"}),
    _write("write_v2", reads=("read_plan", "look", "look_v2")),
)


def test_each_condition_that_keeps_an_answer_from_being_held_has_its_own_code(modules):
    print("Testing the codes of the gather-again decision...")
    progress = importlib.import_module("functions_orchestration_progress")
    gather = {"step_id": "look", "capability_id": "web_search", "role": "gather", "enabled": True}
    analyze = {"step_id": "read", "capability_id": "document_analyze", "role": "reason", "enabled": True}
    write = {"step_id": "write", "capability_id": "compose", "role": "reason", "enabled": True}

    def decision(settings=ON, steps=(gather, write), attempt=1, followed=True, gap_round=None):
        return progress.gather_again_decision(
            settings, list(steps), attempt_index=attempt, followed=followed, final_step_id="write",
            gap_round=gap_round,
        )

    assert decision() is None
    for name in ON:
        assert decision({**ON, name: False}) == progress.GATHER_AGAIN_SETTING_OFF == "setting_off"
    assert decision(followed=False) == decision(followed=None) == progress.GATHER_AGAIN_NOT_FOLLOWED == "not_followed"
    assert decision(attempt=2) == progress.GATHER_AGAIN_NOT_FIRST_ATTEMPT == "not_first_attempt"
    assert decision({**ON, "chat_orchestration_max_recovery_rounds": 0}) == progress.GATHER_AGAIN_NO_ROUNDS
    assert progress.GATHER_AGAIN_NO_ROUNDS == "no_rounds"
    # An attempt that runs a round of the gap loop may hold its answer again, within the limit
    # (from 1.0.145).
    assert decision(attempt=2, gap_round={"round": 1}) is None
    assert decision({**ON, "chat_orchestration_max_recovery_rounds": 1}, attempt=2, gap_round={"round": 1}) == "no_rounds"
    acting_id = sorted(progress.external_effect_capability_ids() | progress.approval_floor_capability_ids())[0]
    acting = {"step_id": "act", "capability_id": acting_id, "role": "reason", "enabled": True}
    assert decision(steps=(gather, write, acting)) == progress.GATHER_AGAIN_ACTING_STEP == "acting_step"
    # A plan whose only read is an analysis has nothing it may gather with (most of run 19).
    assert decision(steps=(analyze, write)) == progress.GATHER_AGAIN_NO_GATHER_STEP == "no_gather_step"
    assert decision(steps=({**gather, "enabled": False}, write)) == "no_gather_step"
    # The planner decides while the answer step waits, so no step may run after it unless it
    # reads the answer (from 1.0.145).
    assert decision(steps=(write, gather)) == progress.GATHER_AGAIN_STEP_AFTER_ANSWER == "step_after_answer"
    assert decision(steps=(gather, write, {**analyze, "depends_on": ["write"]})) is None
    # The conditions are read in order: the first one not met is the one recorded.
    assert decision({**ON, "enable_chat_orchestration_gather_again": False}, steps=(write,), attempt=2) == "setting_off"
    assert decision(steps=(write,), attempt=2) == "not_first_attempt"
    print("Test passed!")


def test_a_plan_for_a_gap_must_gather_again_and_another_query_does(modules):
    print("Testing the rule a plan given for a gap meets...")
    successor = importlib.import_module("functions_orchestration_plan_successor")
    schema = importlib.import_module("functions_orchestration_schema")
    record = _record()
    revision = successor.PlanRevision(record, record["execution_steps"], {"read_plan", "look"}, gap=GAP)
    assert revision.held == ["write"] and revision.new_gather is None
    # The planner is told the gap, what the check found, and the replies it may give.
    told = revision.context()["gap"]
    assert told["answer_step_id"] == "write" and told["cannot_be_filled_reasons"] == REASONS
    assert told["the_answer_met_these_only_by_stating_what_was_not_found"] == [{
        "id": "forecast", "requirement": GAPS[0]["requirement"], "what_the_check_found": GAPS[0]["reason"],
        "gap_kinds": ["information_missing"],
    }]
    # How many sources each completed gather returned.
    completed = {step["step_id"]: step for step in revision.context()["completed_steps"]}
    assert (completed["look"]["sources_returned"], completed["read_plan"]["sources_returned"]) == (2, 1)

    for plan in (ANSWER_AGAIN, SAME_READ_AGAIN):
        with pytest.raises(schema.PlanValidationError) as refused:
            revision._require_gather(plan)
        assert (refused.value.code, refused.value.rule) == ("plan_revision_invalid", "no_new_gather_step")
        assert refused.value.feedback == {
            "rule": "no_new_gather_step", "completed_gather_steps": ["look", "read_plan"],
            "cannot_be_filled_reasons": REASONS,
        }
        assert revision.new_gather == []
    # A gather step that is turned off does not run, so it gathers nothing.
    off = _plan(_step("look_v2", "web_search", role="gather", arguments={"query": "range forecast"}, enabled=False),
                _write("write_v2"))
    with pytest.raises(schema.PlanValidationError):
        revision._require_gather(off)

    assert revision._require_gather(NEW_READ) is None
    assert revision.new_gather == revision.new_gather_steps(NEW_READ) == ["read_brief"]
    # Another query of the web the attempt searched is new (from 1.0.145), and so is a search
    # of the person's whole selection or a deeper read with another capability.
    assert revision._require_gather(NEW_QUERY) is None and revision.new_gather == ["look_v2"]
    selection = _plan(
        _step("search_all", "document_search", role="gather", arguments={"query": "exercise area"}),
        _write("write_v2", reads=("read_plan", "look", "search_all")),
    )
    deep = _plan(
        _step("dig", "deep_research", role="gather", arguments={"query": "Friday forecast"}),
        _write("write_v2", reads=("read_plan", "look", "dig")),
    )
    assert revision._require_gather(selection) is None and revision._require_gather(deep) is None
    # A completed read the plan does not keep, run again as it was, is the same read.
    unkept = successor.PlanRevision(record, record["execution_steps"], set(), gap=GAP)
    assert unkept.new_gather_steps(ANSWER_AGAIN) == [] and unkept.new_gather_steps(NEW_READ) == ["read_brief"]

    # A revision with no gap is checked as before: nothing asks it to gather.
    other = _record(waiting=False)
    plain = successor.PlanRevision(other, other["execution_steps"], {"read_plan", "look"})
    assert plain.held == [] and "gap" not in plain.context() and plain.new_gather is None
    # The rule that read the turn's unused web capabilities as something new is gone.
    assert not hasattr(successor, "HELD_ANSWER_RULE") and not hasattr(successor.PlanRevision, "require_gather")
    print("Test passed!")


def _decide(route, monkeypatch, outcome, *, record=None, budget=None, facts=None):
    """The route's decision, with the real revision and ledger and the planner's outcome given.

    ``outcome`` is what the planning call returned, or the exception it raised. The revision's
    check is the real gather rule; the rest of its check is the planning call's.
    """
    successor = importlib.import_module("functions_orchestration_plan_successor")

    class Checked(successor.PlanRevision):
        def check(self, document):
            self._require_gather(document)
            return document

    saved, logged, built = [], [], []
    monkeypatch.setattr(route, "revision_basis", lambda saved_record: (
        saved_record["execution_steps"], {"read_plan", "look"},
    ))
    monkeypatch.setattr(route, "PlanRevision", Checked)
    monkeypatch.setattr(route, "_step_findings", lambda *args: {})

    def build(record_, request, user_id, settings, **options):
        built.append(options["successor"])
        if isinstance(outcome, Exception):
            raise outcome
        return deepcopy(outcome)

    monkeypatch.setattr(route, "build_plan_edit_outcome", build)
    for name in (
        "_request_identity", "_conversation_context_for_run", "_authorize_context_conversation",
        "_load_ledger", "_result_alias_facts", "_plan_result_options",
    ):
        monkeypatch.setattr(route, name, lambda *args, **options: {})
    monkeypatch.setattr(route, "update_orchestration_run", lambda run_id, user_id, updates, **options: saved.append(updates))

    def read(*args, **options):
        if isinstance(record, Exception):
            raise record
        return deepcopy(record or _record())

    monkeypatch.setattr(route, "get_orchestration_run", read)
    monkeypatch.setattr(route, "log_event", lambda message, extra=None, **options: logged.append((message, extra)))
    if budget is not None:
        monkeypatch.setattr(route, "turn_call_budget", lambda settings: budget)
    context = SimpleNamespace(run_id="run-1", conversation_id="conversation-1", turn_id="turn-1", attempt_index=1)
    asked = {"step_id": "write", "gaps": GAPS, "gathered": GATHERED, "round": 1, "earlier": None, **(facts or {})}
    decision = route._decide_gap("run-1", "conversation-1", "owner", {**ON, "chat_orchestration_max_recovery_rounds": 3}, context, asked, person_approves=True)
    [extra] = [extra for message, extra in logged if "decided about a gap" in message]
    entries = route.ledger_of(context).entries()
    assert all("unrecorded" not in entry for entry in entries)
    return decision, saved, entries, extra, built


def test_the_route_saves_the_planners_plan_for_a_gap_with_the_round_it_begins(modules, monkeypatch):
    print("Testing the route's decision about a gap...")
    route = modules.route
    loop = importlib.import_module("functions_gap_loop")

    decision, saved, entries, extra, [revision] = _decide(route, monkeypatch, {"kind": "plan", "document": NEW_QUERY})
    assert decision == {"outcome": "gather", "gather_step_ids": ["look_v2"]}
    # The planner was given the gap, with what each step returned.
    assert revision.gap == GAP and (revision.round_number, revision.round_limit) == (1, 3)
    # The plan is saved as the plan the next attempt runs, with the round it begins.
    [update] = saved
    assert update["plan_revision"]["status"] == "accepted" and update["plan_revision"]["plan"] == NEW_QUERY
    # It names the answer step whose answer the round revises (gap round speed).
    assert update["plan_revision"]["gap"] == loop.gap_round_facts(1, ["look_v2"], GAPS, GATHERED, held_step_id="write")
    assert update["plan_revision"]["gap"]["held"] == {"step_id": "write"}
    told, recovered = entries
    assert (told["phase"], told["author"], told["kind"], told["code"]) == ("plan", "planner", "observation", "answer_states_gap")
    assert (told["count"], told["round"], told["round_limit"]) == (1, 1, 3)
    assert (recovered["phase"], recovered["author"], recovered["kind"]) == ("answer", "planner", "recovery")
    assert (recovered["outcome"], recovered["step_id"], recovered["round"]) == ("gather", "write", 1)
    # The log carries counts and codes only.
    assert (extra["stage"], extra["gap_outcome"], extra["gather_step_count"]) == ("gap_loop", "gather", 1)
    assert (extra["information_gap_count"], extra["gathered_step_count"], extra["gathered_source_count"]) == (1, 2, 3)
    assert extra["needs_approval"] is False and extra["error_type"] is None
    assert "forecast" not in json.dumps(extra, default=str)

    # A later round keeps what the earlier ones returned.
    earlier = loop.gap_round_facts(1, ["look_v2"], GAPS, GATHERED)
    decision, saved, entries, extra, _built = _decide(
        route, monkeypatch, {"kind": "plan", "document": NEW_READ},
        facts={"round": 2, "earlier": earlier, "gathered": {"look_v2": {"sources": 1, "keys": ["d" * 64]}}},
    )
    gap = saved[0]["plan_revision"]["gap"]
    assert gap["round"] == 2 and set(gap["evidence"]) == {"look", "read_plan", "look_v2"}
    assert entries[-1]["round"] == 2

    # What a gap that is a claim item covers is saved with the round (from 1.0.145), so the next
    # attempt's check, which lists its items again, is matched to it by that and not by its id.
    covered = {"forecast": {"request_parts": ["r1"], "deliverables": ["answer"]}}
    decision, saved, entries, extra, _built = _decide(
        route, monkeypatch, {"kind": "plan", "document": NEW_QUERY}, facts={"anchors": covered},
    )
    assert saved[0]["plan_revision"]["gap"]["anchors"] == covered

    # A workflow limit counted again while planning is saved with the plan (from 1.0.377): the
    # next attempt is checked against it. A turn without a workflow context saves none.
    counted = {"limits": {"quota_used": 20, "quota_limit": 20}, "quota_reached": True}
    assert "workflow_planning" not in saved[0]
    _decision, saved, _entries, _extra, _built = _decide(route, monkeypatch, {
        "kind": "plan", "document": NEW_QUERY, "turn_context": {"workflow_planning": counted},
    })
    assert saved[0]["workflow_planning"] == counted
    print("Test passed!")


@pytest.mark.parametrize("case", ["cannot_be_filled", "refused", "planner_failed", "budget", "unavailable"])
def test_the_route_delivers_the_answer_when_no_plan_gathers_again(modules, monkeypatch, case):
    print(f"Testing the route's decision when {case}...")
    route = modules.route
    planner = importlib.import_module("functions_orchestration_planner")
    outcome = {
        "cannot_be_filled": {"kind": "cannot_be_filled", "reason": "needs_the_person"},
        # The planner's correction allowance was spent on plans that gather nothing new.
        "refused": {"kind": "plan", "document": ANSWER_AGAIN},
        "planner_failed": planner.PlannerError("The planner could not be reached.", code="planner_unavailable"),
        "budget": {"kind": "plan", "document": NEW_QUERY},
        "unavailable": {"kind": "plan", "document": NEW_QUERY},
    }[case]
    decision, saved, entries, extra, built = _decide(
        route, monkeypatch, outcome, budget=0 if case == "budget" else None,
        record=RuntimeError("The run could not be read.") if case == "unavailable" else None,
    )
    expected = {
        "cannot_be_filled": {"outcome": "cannot_be_filled", "reason": "needs_the_person"},
        "refused": {"outcome": "no_plan_accepted", "code": "plan_revision_invalid", "rule": "no_new_gather_step"},
        "planner_failed": {"outcome": "no_plan_accepted", "code": "planner_unavailable"},
        "budget": {"outcome": "turn_call_budget"},
        "unavailable": {"outcome": "decision_unavailable"},
    }[case]
    assert decision == expected
    # Nothing is saved: the answer is delivered now, by this attempt.
    assert saved == []
    recovered = entries[-1]
    assert (recovered["kind"], recovered["outcome"]) == ("recovery", expected["outcome"])
    assert recovered.get("rule") == expected.get("reason") and recovered.get("code") == expected.get("code")
    # The planner is not asked when the turn's calls are spent or the run cannot be read.
    assert (len(built) == 0) is (case in ("budget", "unavailable"))
    assert extra["gap_outcome"] == expected["outcome"]
    assert extra["error_type"] == {
        "refused": "PlanValidationError", "planner_failed": "PlannerError", "unavailable": "RuntimeError",
    }.get(case)
    print("Test passed!")


def test_an_attempt_the_server_follows_is_given_the_decision(modules, monkeypatch):
    print("Testing the decision an attempt is given...")
    route = modules.route
    calls = []
    monkeypatch.setattr(route, "_decide_gap", lambda *args, **facts: calls.append(args) or {"outcome": "gather"})
    execution = SimpleNamespace(context=SimpleNamespace())
    route._follow_attempt(
        execution, run_id="run-1", conversation_id="conversation-1", user_id="owner", settings=ON, followed=True,
        driver=route.request_driver(),
    )
    assert execution.context.failure_followed is True
    assert execution.context.gap_decider({"step_id": "write"}) == {"outcome": "gather"}
    [(run_id, conversation_id, user_id, settings, context, facts)] = calls
    assert (run_id, conversation_id, user_id, context, facts) == (
        "run-1", "conversation-1", "owner", execution.context, {"step_id": "write"},
    )
    # An attempt nothing follows holds no answer, so nothing is asked.
    route._follow_attempt(
        execution, run_id="run-1", conversation_id="conversation-1", user_id="owner", settings=ON, followed=False,
        driver=route.request_driver(),
    )
    assert execution.context.failure_followed is False and execution.context.gap_decider is None
    print("Test passed!")


def test_an_answer_that_is_not_held_records_the_condition_it_did_not_meet(modules):
    print("Testing the record of the gather-again decision...")
    composition = importlib.import_module("functions_orchestration_composition")
    progress = importlib.import_module("functions_orchestration_progress")
    turn_ledger = importlib.import_module("functions_orchestration_turn_ledger")
    context = SimpleNamespace(
        run_id="run-1", conversation_id="conversation-1", turn_id="turn-1", completeness_final_step="write",
        attempt_index=1, failure_followed=True,
        gather_again_reason=progress.GATHER_AGAIN_NO_GATHER_STEP, gather_again_admitted=False,
    )
    stated = [{"id": "forecast", "requirement": "Give the Friday forecast.", "reason": "No page names the area."}]
    report = {}
    reason = composition._gap_not_held(
        {"step_id": "write", "capability_id": "compose"}, context, {"status": "complete"}, report, stated,
        delivered_with_gaps=False,
    )
    assert reason == "no_gather_step"
    assert (report["gather_again"], report["gather_again_skipped"]) == ("delivered", "no_gather_step")
    [entry] = [
        entry for entry in turn_ledger.ledger_of(context).entries(kind="observation", run_id="run-1")
        if entry.get("code") == progress.ANSWER_STATES_GAP_CODE
    ]
    assert (entry["outcome"], entry["rule"], entry["count"]) == ("delivered", "no_gather_step", 1)
    assert (composition.GATHER_AGAIN_HELD, composition.GATHER_AGAIN_DELIVERED) == ("held", "delivered")
    print("Test passed!")


# OWEB-06: a forecast page for one town, the exercise area only the person's plan places.
REQUEST = "What is the forecast for the exercise area on Friday?"
CLAIM = "The forecast for the exercise area on Friday is rain."
EVIDENCE = {
    "exercise_plan": "The exercise area is the range north of the depot at Harlow Ridge.",
    "forecast_page": "Forecast for Harlow Ridge: rain on Friday.",
}
CONTRACT = {"knowledge_basis": "sources", "response_policy": "available_information"}
INSTRUCTION = {"instruction": "Answer from the inputs.", "approved_request": REQUEST}


class WebModel:
    """Answers each kind of call; the evidence call says whether the page states it of the area."""

    def __init__(self, *, verdict="supports", same_subject=False, link=""):
        self.verdict, self.same_subject, self.link = verdict, same_subject, link
        self.calls = []

    def __call__(self, messages, stage, *, response_format=None):
        payload = json.loads(messages[-1]["content"])
        self.calls.append((stage, messages[0]["content"], payload, response_format))
        if stage == "completeness_claim_items":
            return json.dumps({"items": [{"what": "The Friday forecast for the exercise area", "request_parts": ["r1"]}]})
        if stage == "completeness_claim_labels":
            return json.dumps({"labels": {
                unit_id: {"role": "source", "addresses": ["i1"], "rests_on": []} for unit_id in payload["label"]
            }, "person_only": []})
        if stage == "completeness_claim_evidence":
            web = payload.get("web_pieces") or []
            return json.dumps({"verdicts": {
                claim["id"]: {
                    "verdict": self.verdict, "piece": "forecast_page",
                    "wording": "Dry on Friday." if self.verdict == "contradicts" else "",
                    **({"same_subject": self.same_subject, "link": self.link} if web else {}),
                } for claim in payload["claims"]
            }})
        raise AssertionError(f"Unexpected stage {stage}")


def _assess(claims, model, public=("forecast_page",)):
    completeness = importlib.import_module("functions_task_completeness")
    requirements, record = claims.assess_claims(
        CLAIM, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, invoke=model,
        obligations=completeness.NARRATIVE_OBLIGATIONS, public=public,
    )
    return {item["id"]: item for item in requirements}, record


def test_a_web_page_states_a_claim_of_what_the_claim_names_or_a_piece_links_them(modules):
    print("Testing claims a page of the public web supports...")
    claims = importlib.import_module("functions_claim_check")
    gathering = importlib.import_module("functions_answer_gathering")

    # The page states it of a town; nothing says the town is the exercise area.
    model = WebModel()
    requirements, record = _assess(claims, model)
    assert requirements["supported_claims"]["status"] == "unsupported"
    [finding] = record["findings"]
    assert finding == {
        "kind": "unsupported", "part": "u1", "sentence": CLAIM, "claim_kind": "source", "unlinked": ["forecast_page"],
    }
    # The answer step is given that fact, and is told what it means.
    assert claims.answer_findings(record["findings"])[0]["unlinked"] == ["forecast_page"]
    assert "unlinked, when given, names inputs from the public web" in gathering.ANSWER_AGAIN_POLICY
    assert (record["counts"]["web_piece_count"], record["counts"]["unlinked_claim_count"]) == (1, 1)
    # The evidence call names the pages of the web, by the capability that produced them, and asks of each verdict.
    [(stage, policy, payload, response_format)] = [call for call in model.calls if call[0] == "completeness_claim_evidence"]
    assert payload["web_pieces"] == ["forecast_page"] and policy == f"{claims.ASK_POLICY}\n{claims.WEB_PIECES_POLICY}"
    verdict = response_format["json_schema"]["schema"]["$defs"]["verdict"]
    assert verdict["required"] == ["verdict", "piece", "wording", "same_subject", "link"]
    assert sorted(verdict["properties"]["link"]["enum"]) == ["", "exercise_plan", "forecast_page"]
    assert verdict["properties"]["same_subject"] == {"type": "boolean"}

    # The person's plan places the area at the town the page names: the claim stands.
    requirements, record = _assess(claims, WebModel(link="exercise_plan"))
    assert requirements["supported_claims"]["status"] == "satisfied" and record["findings"] == []
    assert record["counts"]["unlinked_claim_count"] == 0
    # A page that states it of the area itself needs no link.
    requirements, record = _assess(claims, WebModel(same_subject=True))
    assert requirements["supported_claims"]["status"] == "satisfied"

    # A page about something else does not contradict the claim either.
    requirements, record = _assess(claims, WebModel(verdict="contradicts"))
    assert requirements["supported_claims"]["status"] == "unsupported"
    assert [finding["kind"] for finding in record["findings"]] == ["unsupported"]

    # Evidence with no page of the web is asked exactly as before: no web_pieces, no other fields.
    model = WebModel()
    requirements, record = _assess(claims, model, public=())
    [(stage, policy, payload, response_format)] = [call for call in model.calls if call[0] == "completeness_claim_evidence"]
    assert "web_pieces" not in payload and policy == claims.ASK_POLICY
    assert response_format["json_schema"]["schema"]["$defs"]["verdict"]["required"] == ["verdict", "piece", "wording"]
    assert requirements["supported_claims"]["status"] == "satisfied"
    assert record["counts"]["web_piece_count"] == 0
    print("Test passed!")


def test_the_verdict_on_a_web_page_is_read_by_fixed_rules(modules):
    print("Testing the verdicts of a call that holds a page of the public web...")
    claims = importlib.import_module("functions_claim_check")
    pieces, web = ["exercise_plan", "forecast_page"], ["forecast_page"]

    def read(**verdict):
        return claims.normalize_verdicts(json.dumps({"verdicts": {"u1": {
            "verdict": "supports", "piece": "forecast_page", "wording": "", **verdict,
        }}}), ["u1"], pieces, web)["u1"]

    assert read(same_subject=False, link="") == {"verdict": "silent", "piece": "", "wording": "", "unlinked": "forecast_page"}
    # A page cannot link itself to what the claim names.
    assert read(same_subject=False, link="forecast_page")["unlinked"] == "forecast_page"
    assert read(same_subject=False, link="exercise_plan") == {
        "verdict": "supports", "piece": "forecast_page", "wording": "", "link": "exercise_plan",
    }
    assert read(same_subject=True, link="") == {"verdict": "supports", "piece": "forecast_page", "wording": ""}
    # Both fields are required of a call that holds a page, and a link names a piece of the call.
    for broken in ({"link": ""}, {"same_subject": "no", "link": ""}, {"same_subject": False}):
        with pytest.raises(claims.ClaimCheckError) as error:
            read(**broken)
        assert error.value.details == {"reply_rule": "verdict_invalid"}
    with pytest.raises(claims.ClaimCheckError) as error:
        read(same_subject=False, link="weather_service")
    assert error.value.details == {"evidence_rule": "evidence_reference_unknown"}
    # A verdict on a document is not read for these fields.
    assert claims.normalize_verdicts(json.dumps({"verdicts": {"u1": {
        "verdict": "supports", "piece": "exercise_plan", "wording": "", "same_subject": False, "link": "",
    }}}), ["u1"], pieces, web)["u1"] == {"verdict": "supports", "piece": "exercise_plan", "wording": ""}
    # A call with no page of the web has the schema it always had.
    plain = claims.verdicts_response_format(["u1"], pieces)["json_schema"]["schema"]["$defs"]["verdict"]
    assert plain["required"] == ["verdict", "piece", "wording"]
    assert set(plain["properties"]) == {"verdict", "piece", "wording"}
    print("Test passed!")


def test_the_pages_of_the_web_are_named_by_the_capability_that_produced_them(modules):
    print("Testing which inputs are pages of the public web...")
    registry = importlib.import_module("functions_orchestration_registry")
    composition = importlib.import_module("functions_orchestration_composition")
    assert registry.public_web_capability_ids() == frozenset({"web_search", "url_fetch", "deep_research"})

    def reader(capability_id):
        return SimpleNamespace(reference=SimpleNamespace(producer=SimpleNamespace(capability_id=capability_id)))

    readers = {
        "forecast_page": reader("web_search"), "fetched": reader("url_fetch"), "report": reader("deep_research"),
        "exercise_plan": reader("document_search"), "notes": reader("compose"), "unknown": object(),
    }
    assert composition._public_web_inputs(readers, set(readers)) == ("fetched", "forecast_page", "report")
    # Only inputs that are pieces of the check's evidence.
    assert composition._public_web_inputs(readers, {"forecast_page", "exercise_plan"}) == ("forecast_page",)
    assert composition._public_web_inputs(None, {"forecast_page"}) == ()
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
