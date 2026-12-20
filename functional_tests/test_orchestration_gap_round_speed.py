#!/usr/bin/env python3
# test_orchestration_gap_round_speed.py
"""
Functional test for a faster round of the gap loop.
Version: 1.0.XXX
Implemented in: 1.0.XXX

This test ensures that a round of the gap loop revises the answer it set out to fill instead of
writing and checking a whole answer again, and keeps every guarantee of the check:

- the check keeps a verdict by the pieces its call held (check version 12): a claim whose
  wording did not change keeps the verdicts of every earlier call whose pieces are all unchanged
  by digest, and is asked only of the pieces none of them held. A piece the answer step names
  otherwise is found by its digest. A claim a web page stated of something else, or one still
  to be asked of a web page, is asked of its whole pool, since only a call that holds both can
  link them. A changed piece keeps nothing of its call;
- a check of another answer to the same request, deliverables and delivered outputs is given
  the items an earlier check listed; another request lists them again;
- the round names the answer step it set out to fill (``held``), the attempt that runs it loads
  that answer's saved check from the held attempt's store, and its answer step writes once from
  the held answer, given every statement of what was not found as a ``stated_gap`` finding that
  names the inputs the round gathered;
- a contradiction a new piece shows in a continued answer is delivered in the note, as every
  contradiction is (decided 2026-12-07), never a failed step;
- every call of the answer step and its check is counted and timed by stage, and the step's
  record keeps it;
- on the saved attempts of run 25 (OWEB-09), what each round keeps and what it asks.
"""

import importlib
import json
import os
import sys
from copy import copy, deepcopy
from pathlib import Path
from types import SimpleNamespace

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_claim_check import (  # noqa: E402
    ANSWER, CLAIM_POLICY, CONTRACT, EVIDENCE, INSTRUCTION, SIGNED, Model, _assess,
)
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.claim_check_stand_in import claim_check_reply  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")
loop = importlib.import_module("functions_gap_loop")
progress = importlib.import_module("functions_orchestration_progress")
successor = importlib.import_module("functions_orchestration_plan_successor")

SAVED = json.loads(
    (Path(__file__).parent / "fixtures" / "orchestration_run25_gap_rounds_saved_attempts.json").read_text(
        encoding="utf-8",
    )
)
# The pieces the stand-in model holds the claims to: the contract file supports two claims.
VERDICTS = {"u1": {"contract_file": "supports"}, "u2": {"contract_file": "supports"}}


def _evidence_calls(model):
    return [pieces for stage, pieces in model.calls if stage == "completeness_claim_evidence"]


# ------------------------------------------------------------------------------------------
# The check: verdicts kept per piece, items kept per request scope
# ------------------------------------------------------------------------------------------

def test_a_round_that_adds_a_piece_asks_unchanged_claims_only_of_it():
    print("Testing verdicts kept by the pieces their call held...")
    first = Model(verdicts=VERDICTS)
    held, record = _assess(first)
    assert _evidence_calls(first) == [["contract_file", "memo"]]
    # The round adds a piece. Every claim's wording is the same: each is asked of the new piece only.
    added = {**EVIDENCE, "register": "Renewal on 1 March 2027."}
    again = Model(verdicts=VERDICTS)
    requirements, kept = _assess(again, evidence=added, saved=record)
    assert _evidence_calls(again) == [["register"]]
    assert "completeness_claim_items" not in [stage for stage, _pieces in again.calls]
    counts = kept["counts"]
    assert counts["carried_claim_count"] == 0 and counts["partly_carried_claim_count"] == counts["asked_claim_count"]
    assert counts["carried_verdict_set_count"] == 1 and counts["reused_item_count"] == len(record["items"])
    # The outcome is the outcome of asking every piece: nothing the earlier call found is lost.
    assert {key: value["status"] for key, value in requirements.items()} == {
        key: value["status"] for key, value in held.items()
    }
    print("Test passed!")


def test_a_new_piece_that_states_otherwise_is_a_difference():
    print("Testing that a new piece is asked of every unchanged claim...")
    _held, record = _assess(Model(verdicts=VERDICTS))
    added = {**EVIDENCE, "register": "Signed on 9 March."}
    contradicted = Model(verdicts={**VERDICTS, "u1": {"contract_file": "supports", "register": "contradicts"}})
    requirements, kept = _assess(contradicted, evidence=added, saved=record)
    assert _evidence_calls(contradicted) == [["register"]]
    [finding] = [item for item in kept["findings"] if item["kind"] == "contradicted"]
    assert finding["sentence"] == SIGNED and finding["pieces"] == ["register"]
    print("Test passed!")


def test_a_changed_or_renamed_piece_is_read_by_its_digest():
    print("Testing a piece that changed and one the answer step names otherwise...")
    _held, record = _assess(Model(verdicts=VERDICTS))
    # The one call held the memo, which changed: every claim is asked of every piece again.
    changed = Model(verdicts=VERDICTS)
    _requirements, fresh = _assess(changed, evidence={**EVIDENCE, "memo": "Renewal on 1 March 2027."}, saved=record)
    assert _evidence_calls(changed) == [["contract_file", "memo"]]
    assert fresh["counts"]["carried_verdict_set_count"] == 0
    # The same content under other names: nothing is asked, and each verdict names the piece now.
    renamed = Model(verdicts={"u1": {"contract": "supports"}, "u2": {"contract": "supports"}})
    _requirements, kept = _assess(
        renamed, evidence={"contract": EVIDENCE["contract_file"], "note": EVIDENCE["memo"]}, saved=record,
    )
    assert _evidence_calls(renamed) == []
    assert kept["counts"]["carried_claim_count"] == kept["counts"]["claim_count"] - kept["counts"]["proposal_claim_count"]
    assert {
        verdict["piece"] for entry in kept["carried"] for verdict in entry["verdicts"].values() if verdict["piece"]
    } == {"contract"}
    print("Test passed!")


def test_a_claim_a_web_page_may_link_is_asked_of_its_whole_pool():
    print("Testing the claims asked of every piece again...")
    pool = {"contract_file": "a", "memo": "b", "page": "c"}
    sets = [{
        "verdicts": {
            "u1": {"verdict": "supports", "piece": "contract_file", "wording": ""},
            "u2": {"verdict": "silent", "piece": "", "wording": "", "unlinked": "contract_file"},
        },
        "pieces": {"contract_file": "d1", "memo": "d2"},
    }]
    listed = [{"id": "u1", "kind": "source"}, {"id": "u2", "kind": "source"}]
    # A new piece that is a web page: a kept call's piece may be the one that links it.
    assert claims._kept_for_asking(sets, listed, lambda claim: pool, frozenset({"page"})) == []
    # Not a web page: the claim a web page stated of something else is still asked whole.
    kept = claims._kept_for_asking(sets, listed, lambda claim: pool, frozenset())
    assert kept == [{"verdicts": {"u1": sets[0]["verdicts"]["u1"]}, "pieces": sets[0]["pieces"]}]
    # A web page the kept call already held is no reason to ask again.
    held_page = [{**sets[0], "pieces": {"contract_file": "d1", "memo": "d2", "page": "d3"}}]
    assert claims._kept_for_asking(held_page, listed, lambda claim: pool, frozenset({"page"})) == [
        {"verdicts": {"u1": sets[0]["verdicts"]["u1"]}, "pieces": held_page[0]["pieces"]},
    ]
    print("Test passed!")


def test_without_an_earlier_check_every_claim_is_asked_of_every_piece():
    print("Testing the first check of an answer...")
    model = Model(verdicts=VERDICTS)
    _requirements, record = _assess(model)
    assert _evidence_calls(model) == [["contract_file", "memo"]]
    assert record["counts"]["partly_carried_claim_count"] == 0 and record["counts"]["carried_verdict_set_count"] == 0
    # Each call keeps the digest of every piece it held.
    [pieces] = record["call_pieces"].values()
    assert pieces == {name: claims.piece_digests(EVIDENCE)[name] for name in EVIDENCE}
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# The check of a held answer's revision, and its timing
# ------------------------------------------------------------------------------------------

def _invoke(sent):
    def invoke(messages, stage, response_format=None):
        payload = json.loads(messages[-1]["content"])
        sent.append((stage, sorted(payload.get("evidence") or ())))
        return Model(verdicts=VERDICTS)(messages, stage, response_format=response_format)

    return invoke


def test_the_check_of_a_revision_starts_from_the_held_check():
    print("Testing a check that continues a held answer's check...")
    _answer, held = completeness.check_and_correct(
        ANSWER, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, policy=CLAIM_POLICY,
        invoke=_invoke([]), validate=lambda candidate: [], owner_step_id="write",
    )
    sent = []
    added = {**EVIDENCE, "register": "Renewal on 1 March 2027."}
    _answer, state = completeness.check_and_correct(
        ANSWER, instruction=INSTRUCTION, contract=CONTRACT, evidence=added, policy=CLAIM_POLICY,
        invoke=_invoke(sent), validate=lambda candidate: [], owner_step_id="write_v2", continued=held,
    )
    assert state["continued_from_step_id"] == "write"
    assert [stage for stage, _pieces in sent if stage == "completeness_claim_items"] == []
    assert [pieces for stage, pieces in sent if stage == "completeness_claim_evidence"] == [["register"]]
    measures = completeness.check_measures(state)
    assert measures["continued_held_answer"] is True and measures["items_call_count"] == 0
    assert measures["partly_carried_claim_count"] > 0 and measures["reused_item_count"] == len(held["claim_items"])
    # A check of another version, or nothing to continue, starts as a first check does.
    for other in (None, {**held, "claim_check": {**held["claim_check"], "version": claims.CLAIM_CHECK_VERSION - 1}}):
        again = []
        _answer, fresh = completeness.check_and_correct(
            ANSWER, instruction=INSTRUCTION, contract=CONTRACT, evidence=added, policy=CLAIM_POLICY,
            invoke=_invoke(again), validate=lambda candidate: [], continued=other,
        )
        assert "continued_from_step_id" not in fresh
        assert [stage for stage, _pieces in again][0] == "completeness_claim_items"
    print("Test passed!")


def test_every_call_is_counted_and_timed_by_stage():
    print("Testing the calls and milliseconds of an answer's check...")
    _answer, state = completeness.check_and_correct(
        ANSWER, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, policy=CLAIM_POLICY,
        invoke=_invoke([]), validate=lambda candidate: [],
    )
    assert set(state["call_ms"]) == set(state["call_counts"])
    assert all(type(value) is int and value >= 0 for value in state["call_ms"].values())
    state["answer_calls"] = {"answer_write": {"calls": 1, "ms": 42000}}
    report = completeness.public_completeness_report(state)
    assert report["timing"]["write"] == {"calls": 1, "ms": 42000}
    assert report["timing"]["evidence"]["calls"] == state["call_counts"]["completeness_claim_evidence"]
    assert {"items", "labels", "evidence"} <= set(report["timing"])
    # Counts and milliseconds only.
    assert all(set(entry) == {"calls", "ms"} for entry in report["timing"].values())
    measures = completeness.check_measures(state)
    assert measures["evidence_call_ms"] == state["call_ms"]["completeness_claim_evidence"]
    assert measures["check_call_ms"] == sum(state["call_ms"].values())
    assert measures["continued_held_answer"] is False
    print("Test passed!")


def test_a_continued_answer_delivers_a_contradiction_in_the_note():
    print("Testing a contradiction in a continued answer...")
    _answer, held = completeness.check_and_correct(
        ANSWER, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, policy=CLAIM_POLICY,
        invoke=_invoke([]), validate=lambda candidate: [], owner_step_id="write",
    )
    added = {**EVIDENCE, "register": "Signed on 9 March."}
    states = Model(verdicts={**VERDICTS, "u1": {"contract_file": "supports", "register": "contradicts"}})
    _answer, state = completeness.check_and_correct(
        ANSWER, instruction=INSTRUCTION, contract=CONTRACT, evidence=added, policy=CLAIM_POLICY,
        invoke=states, validate=lambda candidate: [], continued=held,
        # The revision is given the difference, and writes the same answer: the difference stays.
        answer_again=lambda current, findings: current + " ",
    )
    assert state["status"] == "incomplete"
    assert completeness.answer_deliverable_with_gaps(state) is True
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# The round names its held answer, and the next attempt revises it
# ------------------------------------------------------------------------------------------

def test_a_round_names_the_answer_step_it_set_out_to_fill():
    print("Testing the round's saved facts...")
    facts = loop.gap_round_facts(1, ["look"], [{"id": "i1"}], {}, held_step_id="write")
    assert facts["held"] == {"step_id": "write"}
    assert "held" not in loop.gap_round_facts(1, ["look"], [{"id": "i1"}], {})
    route = (Path(APP_ROOT) / "route_backend_orchestration.py").read_text(encoding="utf-8")
    decide = route[route.index("def _decide_gap("):route.index("ADMISSION_REFUSALS_THAT_END_AN_ATTEMPT")]
    assert "held_step_id=facts.get('step_id')" in decide
    print("Test passed!")


ON = {
    "enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_plan_revision": True,
    "enable_chat_orchestration_gather_again": True, "enable_chat_orchestration_completeness_check": True,
}
FACTS = "The register lists three sites and gives no figure for 2025."
GAP = "The register does not give the 2025 figure."
HELD_ANSWER = f"Three sites are listed. {GAP}"
GATHER = {"step_id": "look", "capability_id": "web_search", "role": "gather", "enabled": True}


def _round_decider(harness, execution, replies):
    """The route's decision, made with the harness's services, saving the round as the route does."""
    editing = importlib.import_module("functions_orchestration_plan_editing")
    ledgers = importlib.import_module("functions_orchestration_turn_ledger")

    def decide(facts):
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
        plan = revision.check(outcome["document"])
        harness.run_store.update_orchestration_run(
            harness.run_id, "owner", {"plan_revision": harness.recovery.accepted_plan_revision(
                plan, wider=revision.wider, gap=loop.gap_round_facts(
                    facts["round"], revision.new_gather, facts["gaps"], facts["gathered"], earlier=facts["earlier"],
                    held_step_id=facts["step_id"],
                ),
            )}, conversation_id="conversation-1",
        )
        return loop.gap_decision(
            "gather", gather_step_ids=list(revision.new_gather), needs_approval=True if revision.wider else None,
        )

    return decide


def _revision_reply(look):
    reads = {
        "facts": {"binding": input_binding("facts"), "allow_partial": False},
        "look": {"binding": input_binding("look", "evidence"), "allow_partial": False},
    }
    return json.dumps({
        "kind": "plan", "intent": "Say what the register holds, with the 2025 figure.",
        "steps": [
            {"step_id": "facts"}, look,
            {**compose_step(inputs=reads), "title": "Write the answer", "rationale": "", "depends_on": sorted(reads)},
        ],
        "final_response": input_binding("prepare"),
    })


def _claim(harness, child):
    services = harness.services()
    claimed = harness.revisions.claim_plan_run(
        child["id"], "owner", "conversation-1", expected_version=child["edit_version"], settings=harness.settings,
        result_alias_resolver=lambda current: harness.service_bindings.admitted_result_aliases(current, services.results),
    )
    lease = harness.recovery.ExecutionLease(
        claimed, lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1"),
        message_container=harness.messages,
    )
    return claimed, harness.execution.prepare_harness_execution(claimed, settings=harness.settings, lease=lease)


def test_the_attempt_that_runs_a_round_revises_the_held_answer(harness, monkeypatch):
    """The real services: an answer held, the round saved, and the next attempt given the held check."""
    print("Testing the attempt that runs a round of the gap loop...")
    composition = importlib.import_module("functions_orchestration_composition")
    executor = importlib.import_module("functions_orchestration_executor")
    real = progress.gather_again_decision
    monkeypatch.setattr(
        executor, "gather_again_decision",
        lambda settings, steps, **facts: real(settings, [GATHER, *steps], **facts),
    )
    harness.settings.update(ON)
    facts = compose_step("facts")
    facts["arguments"] = {
        "instruction": "State what the register holds.", "knowledge_basis": "general_knowledge",
        "semantic_review": "off",
    }
    harness.create(
        [facts, compose_step(inputs={"facts": {"binding": input_binding("facts"), "allow_partial": False}})],
        replies=[FACTS, HELD_ANSWER], final_response=input_binding("prepare"),
        claim_gaps={GAP: "information_missing"},
    )
    execution = harness.prepare()
    execution.context.failure_followed = True
    look = {
        "step_id": "look", "capability_id": "document_search", "title": "Find the 2025 figure",
        "rationale": "The register does not give it.", "arguments": {"query": "register 2025 figure"},
    }
    execution.context.gap_decider = _round_decider(harness, execution, [_revision_reply(look)] * 2)
    execution.execute()
    parent = harness.read()
    rows = {step["step_id"]: step for step in parent["execution_steps"]}
    assert (rows["prepare"]["status"], rows["prepare"]["failure"]["code"]) == ("failed", "answer_states_gap")
    assert parent["plan_revision"]["gap"]["held"] == {"step_id": "prepare"}
    # The held answer's check was timed, and its record says so.
    assert {"labels", "evidence"} <= set(rows["prepare"]["task_completeness"]["timing"])
    assert rows["prepare"]["task_completeness"]["timing"]["write"]["calls"] == 1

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
    assert child["gap_round"]["held"] == {"step_id": "prepare"}
    claimed, resumed = _claim(harness, child)
    # As the attempt's checkpoints read it: the held answer's own saved check, from the held attempt.
    harness.recovery.validate_resume(claimed, resumed.context, harness.settings, authorize)
    held = resumed.context.gap_held_check
    assert held["step_id"] == "prepare" and held["state"]["candidate"] == HELD_ANSWER
    assert held["state"]["outputs_sha256"] and held["state"]["claim_check"]["version"] == claims.CLAIM_CHECK_VERSION

    # The round's answer step writes from the held answer, given what it said was not found.
    step = next(item for item in claimed["plan"]["steps"] if item["step_id"] == claimed["plan"]["final_response"]["step_id"])
    resumed.context.gap_round = deepcopy(claimed["gap_round"])
    resumed.context.completeness_final_step = step["step_id"]
    state, findings = composition.held_answer(step, resumed.context, step["outputs"])
    assert state is held["state"]
    [stated] = [finding for finding in findings if finding["kind"] == composition.FINDING_STATED_GAP]
    assert stated["new_inputs"] == ["look"] and stated["requested_item"]
    assert GAP in stated["sentence"]
    # Not the turn's answer step, another shape, or no round: nothing is continued.
    assert composition.held_answer({**step, "step_id": "other"}, resumed.context, step["outputs"]) is None
    assert composition.held_answer(step, resumed.context, [{"name": "answer", "kind": "text-v1"}]) is None
    assert composition.held_answer(step, SimpleNamespace(**{
        **vars(resumed.context), "gap_round": None,
    }), step["outputs"]) is None
    # An attempt that runs no round loads nothing.
    plain = {**deepcopy(claimed), "gap_round": None}
    assert harness.recovery._gap_held_check(plain, parent, parent["execution_binding"], authorize) is None
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# Run 25, OWEB-09: what each round keeps and what it asks
# ------------------------------------------------------------------------------------------

WEB_CAPABILITIES = ("web_search", "url_fetch")


def _attempt_pieces(attempt):
    """The answer step's inputs as the check reads them: each by the result it is bound to."""
    step = next(item for item in attempt["steps"] if item["step_id"] == attempt["answer_step_id"])
    capabilities = {item["step_id"]: item["capability_id"] for item in attempt["steps"]}
    values = {
        name: {"result": [spec["binding"]["step_id"], spec["binding"]["output_name"]]}
        for name, spec in step["inputs"].items()
    }
    web = frozenset(
        name for name, spec in step["inputs"].items() if capabilities[spec["binding"]["step_id"]] in WEB_CAPABILITIES
    )
    return step, values, web


def test_the_saved_rounds_of_run_25_keep_every_earlier_input():
    print("Testing what each saved round of OWEB-09 keeps...")
    attempts = SAVED["attempts"]
    measured = []
    for before, after in zip(attempts, attempts[1:]):
        _step, old, old_web = _attempt_pieces(before)
        step, new, web = _attempt_pieces(after)
        statements = [
            {"id": entry["part"], "text": f"statement {entry['part']}", "kind": "absence", "rests_on": []}
            for entry in before["absence_claims"]
        ]
        prior = {
            "version": claims.CLAIM_CHECK_VERSION, "claims": statements,
            "verdicts": [{
                "verdicts": {
                    entry["part"]: {
                        "verdict": entry["verdicts"][0]["verdict"], "piece": entry["verdicts"][0].get("piece") or "",
                        "wording": "",
                    } for entry in before["absence_claims"]
                },
                "pieces": claims.piece_digests(old, web=old_web),
            }],
            "conclusions": {},
        }
        digests = claims.piece_digests(new, web=web)
        sets, _conclusions = claims.carried_verdicts(prior, statements, digests)
        # Every earlier input is kept, the one the planner renamed found by its digest.
        [kept] = sets
        assert len(kept["pieces"]) == len(old) and set(kept["pieces"]) <= set(new)
        added = sorted(set(new) - set(kept["pieces"]))
        gathered = set(before["saved_round"]["gather_step_ids"])
        assert added == sorted(
            name for name, spec in step["inputs"].items() if spec["binding"]["step_id"] in gathered
        )
        # The input the round added is a page of the public web: a kept piece may link it to
        # what a claim names, so each statement is asked of every piece, in the same calls.
        assert set(added) <= web
        assert claims._kept_for_asking(sets, statements, lambda claim: new, web) == []
        measured.append((after["attempt"], len(new), added, len(statements)))
    assert measured == [
        (2, 5, ["verified_fda_manual_sources"], 18),
        (3, 6, ["precise_fda_iom_sources"], 11),
        (4, 7, ["additional_official_iom_sources"], 10),
    ]
    print("Test passed!")


def test_the_saved_rounds_of_run_25_revise_the_held_answer_with_each_statement(harness):
    print("Testing what the revision of each saved held answer is given...")
    composition = importlib.import_module("functions_orchestration_composition")
    attempts = SAVED["attempts"]
    outputs = [{"name": "answer", "kind": "markdown-v1"}]
    given = []
    for before, after in zip(attempts, attempts[1:]):
        step, _values, _web = _attempt_pieces(after)
        state = {
            "status": "complete", "candidate": "The held answer.", "claim_findings": [],
            "outputs_sha256": composition._outputs_digest(outputs),
            "requirements": [{
                "id": "i1", "requirement": "What the person asked for", "status": "satisfied",
                "met_by": "stated_gap", "gap_kinds": ["information_missing"],
                "gap_statements": [
                    {"item": "i1", "part": entry["part"], "said": f"statement {entry['part']}",
                     "pieces": [verdict["piece"] for verdict in entry["verdicts"] if verdict.get("piece")]}
                    for entry in before["absence_claims"]
                ],
            }],
        }
        context = SimpleNamespace(
            gap_held_check={"step_id": before["answer_step_id"], "state": state},
            gap_round=before["saved_round"], completeness_final_step=step["step_id"],
        )
        _state, findings = composition.held_answer({**step, "outputs": outputs}, context, outputs)
        assert {finding["kind"] for finding in findings} == {composition.FINDING_STATED_GAP}
        given.append((len(findings), findings[0]["new_inputs"]))
    # One finding for every statement the held answer made, each naming the input gathered for it.
    assert given == [
        (18, ["verified_fda_manual_sources"]), (11, ["precise_fda_iom_sources"]), (10, ["additional_official_iom_sources"]),
    ]
    print("Test passed!")


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
