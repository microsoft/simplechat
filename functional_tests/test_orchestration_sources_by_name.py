#!/usr/bin/env python3
# test_orchestration_sources_by_name.py
"""
Functional test for sources by name in planning and in the reply.
Version: 0.261.501
Implemented in: 0.261.501

This test ensures that, with the setting on, the planning model is sent a short label for each
document and never its ID, that the plan the server keeps holds the IDs, that a label inside
an instruction becomes the file name, that a label the request does not have is refused by the
plan's own check and corrected, that a step which names no documents gets the selected sources
it can read, that a plan which leaves a selected source unread is told to its planner once and
then accepted with the unread sources stated, and that the reply states them after the answer.
With the setting off none of this changes.
"""

import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_document_planning_recovery import planning, proposal, run_plan  # noqa: E402
from test_orchestration_harness_routes import modules, real_http_harness  # noqa: E402
from test_orchestration_source_kind_planning import LEFT, RIGHT, source_runtime  # noqa: E402
from test_support.orchestration_harness_execution import decoded_frames, input_binding  # noqa: E402

__all__ = ["planning", "modules", "real_http_harness", "source_runtime"]
SETTING = "enable_chat_orchestration_sources_by_name"
SECOND = "document-0"
PRIVATE = "PRIVATE_PROMPT_OR_DOCUMENT_CONTENT"


def on(planning):
    planning.harness.settings[SETTING] = True
    return planning


def sent(harness, call=0):
    """Everything one model call was sent, as one string."""
    return "\n".join(str(message["content"]) for message in harness.model_calls[call]["messages"])


def ledger():
    return importlib.import_module("functions_orchestration_turn_ledger").TurnLedger()


def test_the_planner_is_sent_labels_and_the_plan_keeps_the_ids(planning):
    reply = proposal(["doc:1"])
    reply["steps"][1]["arguments"]["instruction"] = "Summarize doc:1 for the reader."
    kind, plan = run_plan(on(planning), [reply], identifiers=(LEFT,))
    assert kind == "plan"
    request = sent(planning.harness)
    assert '"doc:1"' in request and LEFT not in request
    # The plan the server keeps and runs names the document by its ID.
    assert plan["steps"][0]["arguments"]["document_ids"] == [LEFT]
    # Inside an instruction the label is the file name a person or a later step reads.
    assert plan["steps"][1]["arguments"]["instruction"] == 'Summarize "actual-report.pdf" for the reader.'
    assert "doc:1" not in json.dumps(plan)


def test_with_the_setting_off_the_planner_is_sent_ids_as_before(planning):
    assert planning.harness.settings.get(SETTING) is not True
    kind, plan = run_plan(planning, [proposal([LEFT])], identifiers=(LEFT,))
    assert kind == "plan" and plan["steps"][0]["arguments"]["document_ids"] == [LEFT]
    request = sent(planning.harness)
    assert LEFT in request and "doc:1" not in request
    assert "source_coverage" not in plan


def test_a_label_the_request_does_not_have_is_refused_by_the_plans_own_check(planning):
    record = ledger()
    kind, plan = run_plan(
        on(planning), [proposal(["doc:9"]), proposal(["doc:1"])], identifiers=(LEFT,), ledger=record,
    )
    assert kind == "plan" and plan["steps"][0]["arguments"]["document_ids"] == [LEFT]
    # The finding names the label the planner wrote. No ID of the request is sent with it.
    correction = planning.harness.model_calls[1]["messages"][-1]["content"]
    assert "doc:9" in correction and LEFT not in sent(planning.harness, 1)
    finding = record.entries(kind="finding")[0]
    assert (finding["code"], finding["rule"], finding["outcome"]) == (
        "source_unavailable", "document_authorization_required", "asked_again",
    )


def test_a_step_that_names_no_documents_gets_the_selected_sources_it_can_read(planning):
    reply = proposal(["doc:1"], capability="document_analyze")
    del reply["steps"][0]["arguments"]["document_ids"]
    # The sources are prepared, as the route prepares them: only an available source is connected.
    kind, plan = run_plan(on(planning), [reply], identifiers=(LEFT, SECOND), prepare_sources=True)
    assert kind == "plan"
    assert plan["steps"][0]["arguments"]["document_ids"] == [LEFT, SECOND]
    assert 'Connected the selected documents to step "read".' in plan["validation"]["repairs"]
    assert "source_coverage" not in plan and len(planning.harness.model_calls) == 1


def test_without_the_setting_only_one_selected_source_is_connected(planning):
    reply = proposal([LEFT], capability="document_analyze")
    del reply["steps"][0]["arguments"]["document_ids"]
    with pytest.raises(planning.harness.planner.PlannerError):
        run_plan(planning, [reply] * 2, identifiers=(LEFT, SECOND), prepare_sources=True)
    planning.harness.model_calls.clear()
    kind, plan = run_plan(planning, [reply], identifiers=(LEFT,), prepare_sources=True)
    assert kind == "plan" and plan["steps"][0]["arguments"]["document_ids"] == [LEFT]
    assert 'Connected the selected document to step "read".' in plan["validation"]["repairs"]


def test_an_unread_selected_source_is_told_once_and_the_plan_stands(planning):
    record = ledger()
    kind, plan = run_plan(
        on(planning), [proposal(["doc:1"])] * 2, identifiers=(LEFT, SECOND), ledger=record,
    )
    assert kind == "plan" and len(planning.harness.model_calls) == 2
    # The planner was told which selected source no step reads, by its label, and that the plan
    # is accepted unchanged. It returned the same plan.
    told = planning.harness.model_calls[1]["messages"][-1]["content"]
    assert "It is not a refusal." in told and '"selected_sources_unused"' in told
    assert '"unused_selected_document_ids": ["doc:2"]' in told and SECOND not in sent(planning.harness, 1)
    assert plan["steps"][0]["arguments"]["document_ids"] == [LEFT]
    # The plan says which selected source it does not read, for review and for the reply.
    assert plan["source_coverage"] == {
        "selected_count": 2, "unused": [{"document_id": SECOND, "file_name": "actual-report.pdf"}],
    }
    assert plan["validation"]["repairs"] == [
        "The plan does not read these selected sources: actual-report.pdf. Review this before running.",
    ]
    entries = record.entries()
    assert [(entry["kind"], entry.get("code"), entry.get("outcome")) for entry in entries] == [
        ("call", None, None),
        ("observation", "selected_sources_unused", "asked_again"),
        ("call", None, None),
        ("ended", None, "plan"),
    ]
    assert PRIVATE not in json.dumps(entries) and SECOND not in json.dumps(entries)


def test_a_planner_that_adds_the_source_leaves_nothing_to_state(planning):
    kind, plan = run_plan(
        on(planning), [proposal(["doc:1"]), proposal(["doc:1", "doc:2"])], identifiers=(LEFT, SECOND),
    )
    assert kind == "plan" and plan["steps"][0]["arguments"]["document_ids"] == [LEFT, SECOND]
    assert "source_coverage" not in plan and plan["validation"]["repairs"] == []


def test_a_model_cannot_write_its_own_coverage(planning):
    reply = proposal(["doc:1", "doc:2"])
    reply["source_coverage"] = {"selected_count": 2, "unused": [{"document_id": "doc:1"}]}
    kind, plan = run_plan(on(planning), [reply], identifiers=(LEFT, SECOND))
    assert kind == "plan" and "source_coverage" not in plan


def test_without_the_setting_an_unread_selected_source_is_still_a_refusal(planning):
    with pytest.raises(planning.harness.planner.PlannerError) as failure:
        run_plan(planning, [proposal([LEFT])] * 3, identifiers=(LEFT, SECOND))
    assert failure.value.rule == "selected_documents_missing"
    assert "It is not a refusal." not in sent(planning.harness, 1)


def test_the_plans_own_check_states_coverage_and_still_refuses_what_it_refused(planning):
    schema = planning.harness.schema
    seeds = {"document_ids": [LEFT, SECOND]}
    names = {SECOND: "second.pdf"}

    def plan():
        return {
            "steps": [{
                "step_id": "read", "capability_id": "document_search", "enabled": True,
                "arguments": {"document_ids": [LEFT], "query": "x"},
            }],
            "source_coverage": {"written": "by something else"},
        }

    # A new plan whose planner has not been told is refused, with or without names.
    for options in ({}, {"coverage_names": names}):
        with pytest.raises(schema.PlanValidationError) as refused:
            schema.validate_plan_requirements(plan(), seeds, **options)
        assert refused.value.rule == "selected_documents_missing"
    # Told, it stands: the plan says which selected source it does not read.
    stands = plan()
    schema.validate_plan_requirements(stands, seeds, unused_sources_stand=True, coverage_names=names)
    assert stands["source_coverage"] == {
        "selected_count": 2, "unused": [{"document_id": SECOND, "file_name": "second.pdf"}],
    }
    assert stands["validation"]["repairs"] == [
        "The plan does not read these selected sources: second.pdf. Review this before running.",
    ]
    # A plan edit keeps its review note. It states its coverage only while names are given,
    # and a coverage something else wrote is never kept.
    edited = plan()
    schema.validate_plan_requirements(edited, seeds, allow_changes=True)
    assert "source_coverage" not in edited and edited["validation"]["repairs"] == [
        "The plan does not use all selected documents. Review this change before running.",
    ]
    edited = plan()
    schema.validate_plan_requirements(edited, seeds, allow_changes=True, coverage_names=names)
    assert edited["source_coverage"]["unused"] == [{"document_id": SECOND, "file_name": "second.pdf"}]
    # A plan that reads every selected source carries none.
    complete = plan()
    complete["steps"][0]["arguments"]["document_ids"] = [LEFT, SECOND]
    schema.validate_plan_requirements(complete, seeds, unused_sources_stand=True, coverage_names=names)
    assert "source_coverage" not in complete and "validation" not in complete
    # A selected operation the plan does not use is refused even where unused sources stand.
    with pytest.raises(schema.PlanValidationError) as refused:
        schema.validate_plan_requirements(
            plan(), {**seeds, "web_search": True}, unused_sources_stand=True, coverage_names=names,
        )
    assert refused.value.rule == "selected_documents_and_capabilities_missing"


def test_the_reply_states_the_selected_sources_the_answer_did_not_use(real_http_harness):
    harness = real_http_harness.harness
    record = harness.create(replies=["Exact prepared answer."], final_response=input_binding("prepare"))
    stored = dict(harness.runs.read_item(record["id"], "conversation-1"))
    stored["plan"] = {**stored["plan"], "source_coverage": {
        "selected_count": 2, "unused": [{"document_id": "private-id", "file_name": "actual-data.csv"}],
    }}
    harness.runs.upsert_item(stored)
    execution = harness.prepare()
    done = decoded_frames(execution.execute(emit=lambda frame: None))[-1]
    assert done["status"] == "completed"
    assert done["full_content"] == (
        "Exact prepared answer.\n\nSelected sources this answer did not use: `actual-data.csv`."
    )
    assert "private-id" not in done["full_content"]
    assert harness.assistant_messages()[0]["content"] == done["full_content"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
