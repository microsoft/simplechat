#!/usr/bin/env python3
# test_orchestration_earlier_turn_facts.py
"""
Functional test for earlier turns given to the planner as typed facts.
Version: 1.0.200
Implemented in: 1.0.200

This test ensures that an earlier answer the resolver names is associated by the reply its run
saved (notes included) and bound to an answer step with no inputs under either source policy,
that a turn whose sources were continued from the chat is not asked about the ones it leaves
unread and its reply does not list them, and that the planner's run ledger has one entry per
turn with an outcome of codes, counts and booleans, kept through compaction, including a turn
whose plan was refused.
"""

import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_document_planning_recovery import planning, proposal, run_plan  # noqa: E402
from test_orchestration_harness_routes import modules, real_http_harness  # noqa: E402
from test_orchestration_source_kind_planning import LEFT, source_runtime  # noqa: E402
from test_support.orchestration_results import ResultFixture, complete  # noqa: E402

__all__ = ["planning", "modules", "real_http_harness", "source_runtime"]
SETTING = "enable_chat_orchestration_sources_by_name"
SECOND = "document-0"
SAVED_REPLY = "The earlier answer.\n\nA final check found one point the sources do not settle."


def _runtime_modules():
    import functions_orchestration_context as context
    import functions_orchestration_result_contracts as contracts
    import functions_orchestration_services as services
    import functions_orchestration_source_names as source_names
    import functions_orchestration_turn_ledger as turn_ledger

    return SimpleNamespace(
        context=context, contracts=contracts, services=services, source_names=source_names,
        turn_ledger=turn_ledger,
    )


def _earlier_answer():
    """A real kept answer: the final result of an earlier turn."""
    from functions_orchestration_results import NamedOutput

    fixture = ResultFixture()
    text = "The earlier answer."
    return fixture.save(
        outputs=[NamedOutput("answer", "markdown-v1", text, complete(1))], grounded=False,
    ).output("answer")


class _Reader:
    def __init__(self, calls):
        self.calls = calls

    def read_text(self):
        raise AssertionError("The result text is not read to associate an answer.")

    def recheck(self):
        self.calls.append("recheck")


class _Results:
    def __init__(self):
        self.calls = []

    def open_result(self, reference, **options):
        self.calls.append(("open", options.get("require_current_sources")))
        return _Reader(self.calls)


def _run(reference, **changes):
    return {
        "assistant_message_id": "answer-1", "status": "completed",
        "final_response": reference.to_dict(), "message": SAVED_REPLY, **changes,
    }


def test_an_answer_is_associated_by_the_reply_its_run_saved():
    runtime = _runtime_modules()
    reference = _earlier_answer()
    results = _Results()
    message = {"id": "answer-1", "role": "assistant", "content": SAVED_REPLY + "\n"}
    associated = runtime.services.selected_conversation_results(
        [_run(reference)], {"earlier_1": reference}, results, [message],
    )
    # The saved reply ends with the app's note; the result holds only the answer. Before
    # 1.0.200 the result text was compared and no answer with a note was ever associated.
    assert associated == [{"message_id": "answer-1", "alias": "earlier_1"}]
    assert results.calls == [("open", True), "recheck"]


@pytest.mark.parametrize("changes, content", [
    ({}, "An edited answer."),
    ({"message": None}, SAVED_REPLY),
    ({"status": "failed"}, SAVED_REPLY),
    ({"final_response": None}, SAVED_REPLY),
])
def test_a_changed_reply_or_a_run_without_a_kept_answer_is_not_associated(changes, content):
    runtime = _runtime_modules()
    reference = _earlier_answer()
    message = {"id": "answer-1", "role": "assistant", "content": content}
    assert runtime.services.selected_conversation_results(
        [_run(reference, **changes)], {"earlier_1": reference}, _Results(), [message],
    ) == []


def _bound_plan(planning, *, by_name=True, seed_updates=None):
    planning.harness.settings[SETTING] = by_name
    reference = _earlier_answer()
    record = _runtime_modules().turn_ledger.TurnLedger()
    kind, plan = run_plan(
        planning, [proposal()] * 2, identifiers=(LEFT, SECOND), ledger=record,
        existing_results={"earlier_1": reference}, seed_updates=seed_updates,
        context_updates={
            "request_resolution": {
                "relationship": "follow_up", "requires_retrieval": True, "message_ids": ["answer-1"],
                "conversation_results": [{"message_id": "answer-1", "alias": "earlier_1"}],
            },
            "retained_result_documents": {"earlier_1": [LEFT, SECOND]},
        },
    )
    return kind, plan, record


def test_an_answer_step_with_no_inputs_is_bound_while_sources_are_selected(planning):
    kind, plan, record = _bound_plan(planning)
    assert kind == "plan"
    answer = next(step for step in plan["steps"] if step["capability_id"] == "compose")
    assert list(answer["inputs"]) == ["conversation_answer_1"]
    assert answer["inputs"]["conversation_answer_1"]["binding"]["existing_result"] == "earlier_1"
    assert answer["arguments"]["knowledge_basis"] == "sources"
    # The documents behind the earlier answer are credited: nothing is unread, the planner is
    # not asked again, and the reply has no coverage note.
    assert "source_coverage" not in plan
    assert len(planning.harness.model_calls) == 1
    entries = record.entries()
    assert ("observation", "selected_answers_bound", 1) in [
        (entry["kind"], entry.get("code"), entry.get("count")) for entry in entries
    ]
    assert not [entry for entry in entries if entry.get("code") == "selected_sources_unused"]


def test_the_binding_rule_is_stated_for_both_source_policies(planning):
    from functions_orchestration_planner import PLANNER_SYSTEM_PROMPT

    prompt = PLANNER_SYSTEM_PROMPT if isinstance(PLANNER_SYSTEM_PROMPT, str) else ""
    assert "Under either source_policy, a compose step without named inputs" in prompt
    assert "Each earlier run is one turn, from its last attempt." in prompt


def test_a_continued_scope_is_not_asked_about_and_the_reply_does_not_list_it(planning):
    planning.harness.settings[SETTING] = True
    record = _runtime_modules().turn_ledger.TurnLedger()
    continued = {"source_scope": {
        "state": "none", "origin": "continued", "scope_message_id": "question-1",
        "selection": "selected", "source_count": 2, "document_count": 2,
    }}
    kind, plan = run_plan(
        planning, [proposal(["doc:1"])] * 2, identifiers=(LEFT, SECOND), ledger=record,
        seed_updates=continued,
    )
    assert kind == "plan" and len(planning.harness.model_calls) == 1
    # The plan still records the source it does not read, and that the scope was continued.
    assert plan["source_coverage"]["scope"] == "continued"
    assert [row["document_id"] for row in plan["source_coverage"]["unused"]] == [SECOND]
    assert _runtime_modules().source_names.source_coverage_note(plan) == ""
    assert not [entry for entry in record.entries() if entry.get("code") == "selected_sources_unused"]


def test_a_stated_scope_is_still_asked_about_and_listed(planning):
    planning.harness.settings[SETTING] = True
    stated = {"source_scope": {"state": "stated", "origin": "request", "scope_message_id": "question-1"}}
    kind, plan = run_plan(
        planning, [proposal(["doc:1"])] * 2, identifiers=(LEFT, SECOND), seed_updates=stated,
    )
    assert kind == "plan" and len(planning.harness.model_calls) == 2
    assert "scope" not in plan["source_coverage"]
    assert _runtime_modules().source_names.source_coverage_note(plan)


def _attempt(turn_id, attempt_index, status, **fields):
    return {
        "id": f"run-{turn_id}-{attempt_index}", "turn_id": turn_id, "attempt_index": attempt_index,
        "turn_index": int(turn_id[-1]), "status": status, "user_message_id": f"question-{turn_id}",
        "assistant_message_id": f"answer-{turn_id}", "message": "PRIVATE REPLY TEXT",
        "created_at": f"2026-12-12T00:0{turn_id[-1]}:0{attempt_index}Z", **fields,
    }


def _answer_plan(coverage=None):
    return {
        "steps": [{"step_id": "answer", "capability_id": "compose"}],
        **({"source_coverage": coverage} if coverage else {}),
    }


def _report(status, **fields):
    return {"execution_steps": [{"step_id": "answer", "task_completeness": {"status": status, **fields}}]}


def test_the_ledger_has_one_entry_per_turn_with_its_outcome():
    runtime = _runtime_modules()
    runs = [
        _attempt("t0", 1, "failed", plan=_answer_plan(),
                 failure={"code": "answer_states_gap", "capability_id": "compose", "repeats_on_retry": False,
                          "message": "PRIVATE FAILURE TEXT"},
                 **_report("incomplete")),
        _attempt("t0", 2, "completed", plan=_answer_plan(), final_response={"kind": "markdown-v1"},
                 seeds={"document_ids": [LEFT, SECOND]},
                 **_report("incomplete", delivered_with_gaps=True,
                           gap_decision={"outcome": "cannot_be_filled", "reason": "sources_read_in_full"},
                           requirements=[{"gap_kinds": ["information_missing"]}, {"gap_kinds": []}])),
        _attempt("t1", 1, "completed", plan={"steps": [{"step_id": "propose", "capability_id": "workflow_propose"}]}),
        _attempt("t2", 1, "completed", final_response={"kind": "markdown-v1"},
                 plan=_answer_plan({"selected_count": 2, "unused": [{"document_id": SECOND, "file_name": "PRIVATE.pdf"}]}),
                 outputs=[{"output_format": "csv", "state": "failed", "error_code": "export_failed",
                           "file_name": "PRIVATE.csv"}],
                 **_report("complete")),
    ]
    ledger = runtime.context.build_run_ledger(runs)
    outcomes = [entry["outcome"] for entry in ledger["runs"]]
    assert [entry["run_id"] for entry in ledger["runs"]] == ["run-t0-2", "run-t1-1", "run-t2-1"]
    assert outcomes[0] == {
        "attempts": 2, "ended": "delivered_with_note",
        "answer": {
            "result": True, "check": "incomplete", "delivered_with_gaps": True,
            "gap": {"decision": "cannot_be_filled", "reason": "sources_read_in_full", "kinds": ["information_missing"]},
        },
        "sources": {"selected": 2, "read": 2},
    }
    # A turn that composed no answer has no answer member.
    assert outcomes[1] == {"attempts": 1, "ended": "completed"}
    assert outcomes[2] == {
        "attempts": 1, "ended": "delivered_with_note",
        "answer": {"result": True, "check": "complete", "delivered_with_gaps": False},
        "deliverables": [{"kind": "file", "format": "csv", "state": "failed", "error_code": "export_failed"}],
        "sources": {"selected": 2, "read": 1},
    }
    text = json.dumps(ledger)
    assert "PRIVATE" not in text and "unresolved" not in text


def test_a_failed_turn_and_a_refused_plan_have_typed_failures():
    runtime = _runtime_modules()
    runs = [_attempt("t1", 1, "failed", plan=_answer_plan(), failure={
        "code": "step_failed", "capability_id": "tabular_analyze", "repeats_on_retry": True,
        "execution_code": "column_not_found", "message": "PRIVATE",
    })]
    refused = {
        "id": "question-t0", "role": "user", "timestamp": "2026-12-12T00:00:00Z",
        "metadata": {"_orchestration_planning": {
            "status": "failed", "error_code": "plan_invalid", "error_rule": "selected_documents_missing",
            "error": "PRIVATE ERROR TEXT", "turn_id": "t0",
        }},
    }
    ledger = runtime.context.build_run_ledger(runs, planning_questions=[refused])
    assert [entry["outcome"] for entry in ledger["runs"]] == [
        {"attempts": 1, "ended": "failed",
         "failure": {"stage": "planning", "code": "plan_invalid", "rule": "selected_documents_missing"}},
        {"attempts": 1, "ended": "failed", "answer": {"result": False, "check": "unavailable", "delivered_with_gaps": False},
         "failure": {"stage": "execution", "code": "step_failed", "capability": "tabular_analyze",
                     "repeats_on_retry": True, "execution_code": "column_not_found"}},
    ]
    assert "PRIVATE" not in json.dumps(ledger)


def test_compaction_keeps_how_a_turn_ended_and_whether_its_answer_is_kept():
    runtime = _runtime_modules()
    runs = [
        _attempt(f"t{index}", 1, "completed", final_response={"kind": "markdown-v1"}, plan=_answer_plan(),
                 plan_summary={"intent_summary": "x" * 240}, **_report("complete"))
        for index in range(6)
    ]
    ledger = runtime.context.build_run_ledger(runs, settings={"chat_orchestration_ledger_max_bytes": 1024})
    compacted = [entry for entry in ledger["runs"] if "capabilities_used" not in entry]
    assert ledger["truncated"] is True and compacted
    for entry in compacted:
        assert entry["outcome"] == {"ended": "completed", "attempts": 1, "answer": {"result": True}}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
