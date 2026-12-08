#!/usr/bin/env python3
# test_orchestration_gather_again_new_gather.py
"""
Functional test for gathering again after a held answer, the recorded decision, and pages of
the public web in the answer check (run 19).
Version: 1.0.122
Implemented in: 1.0.96

This test ensures that a plan which follows an attempt holding an answer that states a gap is
accepted only when it runs a step of role gather that is not a completed step again, and that a
plan which only writes the answer again is not accepted (``no_new_gather_step``), so the held
answer is delivered as it stands; that the planner is told the rule in ``held_answer``; that
each condition that keeps an attempt from holding its answer has its own code on the step's
report and in the turn's ledger; and that a claim a page of the public web supports or
contradicts stands on that page only when the page states it of what the claim names, or
another piece links the two (OWEB-06).
"""
import importlib
import json
import os
import sys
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


# What the attempt did not read, as the server recorded it with the held answer (from 1.0.122):
# the person selected a second document that the plan does not read.
SOMETHING_NEW = {"unread_sources": ["doc-brief"], "unused_capabilities": []}


def _record(*, held=True, something_new=SOMETHING_NEW):
    """A failed first attempt: both reads completed, and the answer held or failed otherwise."""
    failure = {"code": "answer_states_gap"} if held else {"code": "step_failed"}
    report = {"gather_again": "held", **({"gather_again_new": something_new} if something_new is not None else {})}
    return {
        "id": "run-1", "conversation_id": "conversation-1", "turn_id": "turn-1", "status": "failed",
        "attempt_index": 1, "seeds": {"document_ids": ["doc-plan", "doc-brief"]}, "plan": _approved(),
        "execution_steps": [
            {"step_id": "read_plan", "capability_id": "document_search", "status": "completed"},
            {"step_id": "look", "capability_id": "web_search", "status": "completed"},
            {"step_id": "write", "capability_id": "compose", "status": "failed", "failure": failure,
             **({"task_completeness": report} if held else {})},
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
# Another search with a capability the attempt used, of what it already read: a new query is not
# something new (from 1.0.122). In run 20 such gathers closed 3 of 14 held answers.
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

    def decision(settings=ON, steps=(gather, write), attempt=1, followed=True):
        return progress.gather_again_decision(settings, list(steps), attempt_index=attempt, followed=followed)

    assert decision() is None
    for name in ON:
        assert decision({**ON, name: False}) == progress.GATHER_AGAIN_SETTING_OFF == "setting_off"
    assert decision(followed=False) == decision(followed=None) == progress.GATHER_AGAIN_NOT_FOLLOWED == "not_followed"
    assert decision(attempt=2) == progress.GATHER_AGAIN_NOT_FIRST_ATTEMPT == "not_first_attempt"
    assert decision({**ON, "chat_orchestration_max_recovery_rounds": 0}) == progress.GATHER_AGAIN_NO_ROUNDS
    assert progress.GATHER_AGAIN_NO_ROUNDS == "no_rounds"
    acting_id = sorted(progress.external_effect_capability_ids() | progress.approval_floor_capability_ids())[0]
    acting = {"step_id": "act", "capability_id": acting_id, "role": "reason", "enabled": True}
    assert decision(steps=(gather, write, acting)) == progress.GATHER_AGAIN_ACTING_STEP == "acting_step"
    # A plan whose only read is an analysis has nothing it may gather with (most of run 19).
    assert decision(steps=(analyze, write)) == progress.GATHER_AGAIN_NO_GATHER_STEP == "no_gather_step"
    assert decision(steps=({**gather, "enabled": False}, write)) == "no_gather_step"
    # The conditions are read in order: the first one not met is the one recorded.
    assert decision({**ON, "enable_chat_orchestration_gather_again": False}, steps=(write,), attempt=2) == "setting_off"
    assert decision(steps=(write,), attempt=2) == "not_first_attempt"
    print("Test passed!")


def test_a_plan_after_a_held_answer_must_gather_something_new(modules):
    print("Testing the rule a plan that follows a held answer meets...")
    successor = importlib.import_module("functions_orchestration_plan_successor")
    schema = importlib.import_module("functions_orchestration_schema")
    record = _record()
    revision = successor.PlanRevision(record, record["execution_steps"], {"read_plan", "look"})
    assert revision.held == ["write"] and revision.new_gather is None
    # The planner is told which answer is held and which plan runs next, before it writes, with
    # what the attempt did not read (from 1.0.122).
    assert revision.context()["held_answer"] == {
        "step_ids": ["write"], **successor.HELD_ANSWER_RULE, "something_new": SOMETHING_NEW,
    }

    for plan in (ANSWER_AGAIN, SAME_READ_AGAIN):
        with pytest.raises(schema.PlanValidationError) as refused:
            revision.require_gather(plan)
        assert (refused.value.code, refused.value.rule) == ("plan_revision_invalid", "no_new_gather_step")
        assert refused.value.feedback == {
            "rule": "no_new_gather_step", "held_answer_steps": ["write"],
            "completed_gather_steps": ["look", "read_plan"],
        }
        assert revision.new_gather == []
    # A gather step that is turned off does not run, so it gathers nothing.
    off = _plan(_step("look_v2", "web_search", role="gather", arguments={"query": "range forecast"}, enabled=False),
                _write("write_v2"))
    with pytest.raises(schema.PlanValidationError):
        revision.require_gather(off)

    assert revision.require_gather(NEW_READ) is None
    assert revision.new_gather == revision.new_gather_steps(NEW_READ) == ["read_brief"]
    # A completed read the plan does not keep, run again as it was, is the same read.
    unkept = successor.PlanRevision(record, record["execution_steps"], set())
    assert unkept.new_gather_steps(ANSWER_AGAIN) == [] and unkept.new_gather_steps(NEW_READ) == ["read_brief"]

    # A new gather step that reads only what the attempt read is not something new (from 1.0.122).
    with pytest.raises(schema.PlanValidationError) as refused:
        revision.require_gather(NEW_QUERY)
    assert (refused.value.code, refused.value.rule) == ("plan_revision_invalid", "gather_reads_nothing_new")
    assert refused.value.feedback == {
        "rule": "gather_reads_nothing_new", "held_answer_steps": ["write"], "new_gather_steps": ["look_v2"],
        "something_new": SOMETHING_NEW,
    }
    # A search of the person's whole selection reads the source left unread, and a web capability
    # the turn may use, when the attempt read none of the web, is something new as well.
    selection = _plan(
        _step("search_all", "document_search", role="gather", arguments={"query": "exercise area"}),
        _write("write_v2", reads=("read_plan", "look", "search_all")),
    )
    assert revision.require_gather(selection) is None
    researched = _record(something_new={"unread_sources": [], "unused_capabilities": ["deep_research"]})
    research = successor.PlanRevision(researched, researched["execution_steps"], {"read_plan", "look"})
    deep = _plan(
        _step("dig", "deep_research", role="gather", arguments={"query": "Friday forecast"}),
        _write("write_v2", reads=("read_plan", "look", "dig")),
    )
    assert research.require_gather(deep) is None
    # With no source left unread, a search of the selection reads what was read before.
    with pytest.raises(schema.PlanValidationError):
        research.require_gather(selection)
    # A held answer saved without what its attempt did not read names nothing new: no plan runs.
    legacy = _record(something_new=None)
    saved_before = successor.PlanRevision(legacy, legacy["execution_steps"], {"read_plan", "look"})
    assert saved_before.something_new == {"unread_sources": [], "unused_capabilities": []}
    with pytest.raises(schema.PlanValidationError) as refused:
        saved_before.require_gather(NEW_READ)
    assert refused.value.rule == "gather_reads_nothing_new"

    # An attempt that holds no answer is not asked to gather: its plan is checked as before.
    other = _record(held=False)
    plain = successor.PlanRevision(other, other["execution_steps"], {"read_plan", "look"})
    assert plain.held == [] and "held_answer" not in plain.context()
    assert plain.require_gather(ANSWER_AGAIN) is None and plain.new_gather is None
    print("Test passed!")


class _Ledger:
    def __init__(self):
        self.entries = []

    def append(self, *scope, **facts):
        self.entries.append((scope, facts))


def _revise(route, monkeypatch, record, plan):
    """The server step with the real revision; its check hands the planner's plan on as written."""
    successor = importlib.import_module("functions_orchestration_plan_successor")

    class Passing(successor.PlanRevision):
        def check(self, document):
            return document

    saved, logged, ledger = [], [], _Ledger()
    monkeypatch.setattr(route, "revision_basis", lambda saved_record: (
        saved_record["execution_steps"], {"read_plan", "look"},
    ))
    monkeypatch.setattr(route, "PlanRevision", Passing)
    monkeypatch.setattr(route, "_step_findings", lambda *args: {})
    monkeypatch.setattr(route, "build_plan_edit_outcome", lambda *args, **options: {"document": plan})
    for name in (
        "_request_identity", "_conversation_context_for_run", "_authorize_context_conversation",
        "_load_ledger", "_result_alias_facts", "_plan_result_options",
    ):
        monkeypatch.setattr(route, name, lambda *args, **options: {})
    monkeypatch.setattr(route, "update_orchestration_run", lambda run_id, user_id, updates, **options: saved.append(updates))
    monkeypatch.setattr(route, "get_orchestration_run", lambda *args, **options: dict(record))
    monkeypatch.setattr(route, "reconcile_for_reading", lambda saved_record, authorize: saved_record)
    monkeypatch.setattr(route, "recovery_projection", lambda saved_record: {"revised_plan_ready": True})
    monkeypatch.setattr(route, "log_event", lambda message, extra=None, **options: logged.append((message, extra)))
    decision = {"kind": "revise_plan", "recovery": "revise_plan", "round": 1, "round_limit": 2}
    accepted = route._revise_failed_plan(record, decision, "owner", {}, ledger)
    [extra] = [extra for message, extra in logged if "asked to revise" in message]
    return accepted, saved, ledger.entries, extra


def test_the_server_does_not_run_a_plan_that_only_writes_the_held_answer_again(modules, monkeypatch):
    print("Testing the server step after a held answer...")
    route = modules.route

    accepted, saved, entries, extra = _revise(route, monkeypatch, _record(), ANSWER_AGAIN)
    assert accepted is False and len(saved) == 1
    refusal = saved[0]["plan_revision"]
    assert refusal["status"] == "not_accepted"
    assert (refusal["code"], refusal["rule"]) == ("plan_revision_invalid", "no_new_gather_step")
    # The turn's record says why, and the log says the attempt held an answer and nothing gathered again.
    scope, facts = entries[-1]
    assert scope == ("attempt", "planner", "recovery")
    assert (facts["outcome"], facts["code"], facts["rule"]) == ("not_accepted", "plan_revision_invalid", "no_new_gather_step")
    assert (extra["revision_outcome"], extra["validation_rule"]) == ("not_accepted", "no_new_gather_step")
    assert (extra["held_answer"], extra["new_gather_step_count"]) == (True, 0)

    # A plan that gathers something new is saved as the plan the next attempt runs.
    accepted, saved, entries, extra = _revise(route, monkeypatch, _record(), NEW_READ)
    assert accepted is True and saved[0]["plan_revision"]["status"] == "accepted"
    assert saved[0]["plan_revision"]["plan"] == NEW_READ
    assert entries[-1][1]["outcome"] == "accepted"
    assert (extra["held_answer"], extra["new_gather_step_count"]) == (True, 1)
    # How much there was to read that the attempt did not (from 1.0.122). Counts only.
    assert (extra["unread_source_count"], extra["unused_capability_count"]) == (1, 0)

    # A plan whose new gather reads only what was read before is not run (from 1.0.122).
    accepted, saved, entries, extra = _revise(route, monkeypatch, _record(), NEW_QUERY)
    assert accepted is False and saved[0]["plan_revision"]["rule"] == "gather_reads_nothing_new"
    assert (extra["validation_rule"], extra["new_gather_step_count"]) == ("gather_reads_nothing_new", 1)

    # After an attempt that holds no answer, the same plan is accepted as before 1.0.96.
    accepted, saved, entries, extra = _revise(route, monkeypatch, _record(held=False), ANSWER_AGAIN)
    assert accepted is True and saved[0]["plan_revision"]["status"] == "accepted"
    assert (extra["held_answer"], extra["new_gather_step_count"]) == (False, None)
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
