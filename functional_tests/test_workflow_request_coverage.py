#!/usr/bin/env python3
# test_workflow_request_coverage.py
"""
Functional test for what a saved workflow's task says was checked for its answer.
Version: 1.0.397
Implemented in: 1.0.397

This test ensures that a task is given what the searches, reads and calls of its work came to,
that its check finds "nothing was found" unsupported when none of them was checked, that its report
names the gaps the answer states, and that the reply carries the server's lines while the saved
output stays the answer alone. The cases are two saved tasks of run 27 (WF-09 and WF-07).
"""

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_orchestration_claim_check import Model  # noqa: E402
from test_orchestration_harness_execution import initialized_application  # noqa: E402,F401 (fixture)
from test_support.claim_check_stand_in import call_stage  # noqa: E402

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "orchestration_run27_absence_cases.json").read_text(encoding="utf-8")
)
SEARCHED, QUERIED = CASES["searched_nothing"], CASES["queried_nothing"]
BUSY = "The web search service is busy right now."


def _child(outcomes, outcome, *, report=None, **options):
    """The saved chat run of the task: one web search, then the answer."""
    record = outcomes.request_record(
        outcome, label="Web search", capability_id="web_search", request={"query": SEARCHED["query"]}, **options,
    )
    failed = outcome not in (outcomes.CALL_RETURNED, outcomes.CALL_NOT_FOUND)
    return {
        "id": "child", "conversation_id": "conversation", "assistant_message_id": "answer",
        "status": "completed", "outcome": "completed", "message_saved": True, "finalization_status": "saved",
        "plan": {
            "steps": [
                {"step_id": "search", "capability_id": "web_search", "role": "gather"},
                {"step_id": "answer", "capability_id": "compose", "role": "reason",
                 "inputs": {"updates": {"binding": {"step_id": "search"}}}},
            ],
            "final_response": {"step_id": "answer"},
        },
        "execution_steps": [
            {"step_id": "search", "status": "failed" if failed else "completed",
             "request_coverage": outcomes.request_coverage([record])},
            {"step_id": "answer", "status": "completed", **({"task_completeness": report} if report else {})},
        ],
    }


@pytest.fixture
def task_of(initialized_application, monkeypatch):  # noqa: F811
    runner = importlib.import_module("functions_workflow_runner")
    results = importlib.import_module("functions_workflow_results")
    chat = importlib.import_module("functions_workflow_chat_execution")
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)

    def check(case, result, *, earlier=(), references=(), consumed=(), person_only=(), task_fields=None, settings=None):
        model = Model(
            labels={unit: tuple(label) for unit, label in case["labels"].items()}, items=case["items"],
            verdicts=case["verdicts"],
        )

        def create(**kwargs):
            reply = json.loads(model(kwargs["messages"], call_stage(kwargs)))
            if "person_only" in reply:
                reply["person_only"] = list(person_only)
            for verdict in (reply.get("verdicts") or {}).values():
                verdict.update(same_subject=True, link="")
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(reply)))], usage=None,
            )

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args: (client, "model", "aoai"))
        workflow = {
            "id": "wf", "user_id": "owner", "definition_version": 2, "task_prompt": case["request"],
            "workflow_reference_sources": list(references),
        }
        task = {"id": "task", "name": "Updates", "type": "instructions", "instructions": case["request"], **(task_fields or {})}
        envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
        envelope["consumed_inputs"] = list(consumed)
        result, envelope = runner._check_workflow_completeness(
            result, envelope, workflow=workflow, task=task, run_id="run", durable=None, unit_key="task",
            settings={"workflow_completeness_max_corrections": 0, **(settings or {})}, earlier_tasks=earlier,
        )
        summary = results.workflow_result_summary(envelope, {"sha256": "a" * 64, "size_bytes": 1})
        reply = runner._merge_workflow_task_execution_results([{
            "task": {"id": "task", "name": "Updates", "order": 1}, "status": "succeeded",
            "result": {**result, "workflow_result": summary},
        }])["reply"]
        return envelope, reply

    def child(outcome, **options):
        return chat.workflow_chat_result(_child(outcomes, outcome, **options), {
            "id": "answer", "conversation_id": "conversation", "role": "assistant", "content": SEARCHED["answer"],
            # The saved run's cited calls: two memories and the clock. None is a source of the answer.
            "agent_citations": [
                {"plugin_name": "Memory", "function_name": "read", "success": True, "outcome": "returned",
                 "function_arguments": {}, "function_result": "A preference."},
            ],
        })

    outcomes = importlib.import_module("functions_call_outcomes")
    return SimpleNamespace(check=check, child=child, runner=runner, results=results)


def _findings(envelope):
    return [item["kind"] for item in envelope["diagnostics"]["task_completeness"]["claim_findings"]]


def _gaps(envelope):
    return [item for item in envelope["task_completeness"]["requirements"] if item.get("gap_kinds")]


def test_wf09_a_task_whose_search_returned_nothing_says_so(task_of):
    envelope, reply = task_of.check(SEARCHED, task_of.child("not_found", count=0))
    assert _findings(envelope) == [] and envelope["task_completeness"]["status"] == "complete"
    # Before: five of five satisfied, no gap named and no line.
    assert _gaps(envelope)
    assert reply == (
        "## Updates\n\nNo updates were found.\n\nWhat was checked for this answer:\n"
        f'- Searched: nothing returned. Web search "{SEARCHED["query"]}". '
        "The source did not say how current its data is."
    )
    # A later task and a file made from the output are given the answer alone.
    assert envelope["outputs"]["text"]["value"] == SEARCHED["answer"]


@pytest.mark.parametrize("outcome, options, line", [
    ("failed", {"code": "provider_rate_limited", "message": BUSY}, BUSY),
    ("not_asked", {"code": "search_disabled"}, "Web search is turned off."),
])
def test_wf09_a_task_whose_search_was_not_made_is_delivered_with_the_finding(task_of, outcome, options, line):
    envelope, reply = task_of.check(SEARCHED, task_of.child(outcome, **options))
    assert _findings(envelope) == ["absence_not_checked"]
    assert envelope["task_completeness"]["delivered_with_gaps"] is True
    assert reply.count("no search, read or call made for this answer completed") == 1
    assert "- Not checked. Web search" in reply and line in reply
    assert "Task failed" not in reply and envelope["outputs"]["text"]["value"] == SEARCHED["answer"]


def _childs_report(task_of):
    """What the child run's own check saved of an absence that nothing was checked for."""
    envelope, _reply = task_of.check(SEARCHED, task_of.child("failed", code="provider_timeout"))
    return envelope["task_completeness"]


@pytest.mark.parametrize("given", [
    {}, {"settings": {"enable_workflow_completeness_check": False}}, {"task_fields": {"file_output": {"format": "docx"}}},
    {"references": [{"title": "Site log", "text": "columns: id, opened_on"}]},
    {"earlier": [{"task": {"id": "first", "name": "Read"}, "completed": True}], "consumed": [{"task_id": "first"}]},
], ids=["its own check states it", "its check is off", "written for a file", "a reference source", "an earlier task"])
def test_the_finding_a_chat_run_left_to_its_task_is_said_once(task_of, given):
    """The run's reply leaves it out, so the task says it whether or not its own check does."""
    child = task_of.child("failed", code="provider_timeout", report=_childs_report(task_of))
    envelope, reply = task_of.check(SEARCHED, child, **given)
    assert reply.count("no search, read or call made for this answer completed") == 1
    assert envelope["outputs"]["text"]["value"] == SEARCHED["answer"]


def test_a_chat_run_that_found_nothing_leaves_nothing_to_its_task(task_of):
    child = task_of.child("not_found", count=0, report={"status": "complete", "requirements": []})
    assert "absence_reports" not in child


EARLIER = [{"task": {"id": "first", "name": "Read"}, "completed": True}]


@pytest.mark.parametrize("given", [
    {"earlier": EARLIER, "consumed": [{"task_id": "first"}]},
    {"references": [{"title": "Site log", "text": "columns: id, opened_on"}]},
])
def test_limit_an_absence_is_not_tied_to_the_input_it_is_about(task_of, given):
    """A limit of the rule, not a goal. It is about the answer and not each statement, so this false
    "No updates were found." passes once the task was given any other result, whatever it is about."""
    envelope, reply = task_of.check(
        SEARCHED, task_of.child("failed", code="provider_rate_limited", message=BUSY), **given,
    )
    assert _findings(envelope) == []
    assert "- Not checked. Web search" in reply, "the reply still says that the search was not completed"


def test_an_earlier_task_this_one_was_not_given_does_not_count(task_of):
    envelope, _reply = task_of.check(
        SEARCHED, task_of.child("failed", code="provider_rate_limited", message=BUSY), earlier=EARLIER,
    )
    assert _findings(envelope) == ["absence_not_checked"]


# What each route gives its check beside the results of its searches: the names it uses.
CHAT_ONLY = ("conversation_history", "saved_memory", "images", "unavailable_inputs", "user_provided_content")
TASK_ONLY = ("submitted_task_context", "tool:0", "tool:1")


@pytest.mark.parametrize("read, chat, task", [
    (False, CHAT_ONLY, TASK_ONLY),
    # A run the plan started: its result, when the answer has it, is an input of its own.
    (False, ("started_workflows",), TASK_ONLY),
    (True, (*CHAT_ONLY, "existing_workflows"), (*TASK_ONLY, "reference:0")),
    (True, ("native_audit_contract",), ("hybrid_citations:0",)),
    (True, ("a_kind_added_later",), ("a_kind_added_later:0",)),
])
def test_one_function_decides_what_was_read_on_both_routes(read, chat, task):
    outcomes = importlib.import_module("functions_call_outcomes")
    failed = outcomes.answer_input("search", outcomes.request_coverage([
        outcomes.request_record("failed", label="Web search", code="provider_timeout"),
    ]))
    for names in (chat, task):
        assert bool(outcomes.unchecked_inputs(outcomes.answer_reads([failed], names))) is not read, names


def test_limit_text_pasted_in_the_request_is_not_a_result_that_was_read(task_of):
    """The other direction of the limit: a true statement about pasted text is a finding when the one
    search beside it failed. The finding is delivered with its note and withholds nothing."""
    outcomes = importlib.import_module("functions_call_outcomes")
    assert outcomes.ANSWER_EVIDENCE_READ["user_provided_content"] is False
    pasted = {**SEARCHED, "request": f"{SEARCHED['request']}\n\nMy draft: the site opens at nine."}
    envelope, reply = task_of.check(pasted, task_of.child("failed", code="provider_timeout"))
    assert _findings(envelope) == ["absence_not_checked"]
    assert envelope["outputs"]["text"]["value"] == SEARCHED["answer"] and reply.startswith("## Updates")


def test_what_only_the_person_can_give_is_asked_under_a_tasks_reply(task_of):
    """Reached in a workflow's reply since its report names the gaps an answer states."""
    check = importlib.import_module("functions_workflow_answer_check")
    envelope, reply = task_of.check(
        SEARCHED, task_of.child("not_found", count=0), person_only=["u1"],
    )
    assert _gaps(envelope) and all(gap["gap_kinds"] == ["person_only"] for gap in _gaps(envelope))
    assert reply.count(check.PERSON_ONLY_HEADING) == 1
    assert check.PERSON_ONLY_HEADING not in envelope["outputs"]["text"]["value"]


def test_wf07_an_agent_tasks_empty_reads_are_stated(task_of):
    result = {"reply": QUERIED["answer"], "agent_citations": [
        {
            "plugin_name": "Reports", "function_name": call["function"], "success": True, "outcome": "not_found",
            "function_arguments": call["arguments"],
            "function_result": {"outcome": "not_found", "reads_only": True, "status_code": 404, "method": "GET",
                                "error_type": "http_status", "message": "No matches found."},
        } for call in QUERIED["calls"]
    ]}
    envelope, reply = task_of.check(QUERIED, result)
    assert envelope["execution"]["status"] == "succeeded" and _findings(envelope) == []
    assert reply.count("Searched: nothing returned. Reports, queryReports") == 2
    assert reply.count("The source did not say how current its data is.") == 2
    # Before, the saved citation kept only ``success: true``.
    saved = envelope["provenance"]["citations"]["agent_citations"]
    assert [item["outcome"] for item in saved] == ["not_found", "not_found"]


def test_a_failed_call_the_service_answered_later_is_made_good(task_of):
    count = importlib.import_module("functions_workflow_validation").failed_workflow_tool_citation_count
    call = {"plugin_name": "Reports", "function_name": "query", "function_arguments": {"code": "ZZZ0"}}
    failed = {**call, "success": False, "outcome": "failed", "function_result": {"error_type": "timeout"}}
    assert count([failed]) == 1
    assert count([failed, {**call, "success": True, "outcome": "not_found"}]) == 0
    assert count([{**call, "success": True, "outcome": "failed"}]) == 1, "the outcome decides"
    assert count([{**call, "success": False}]) == 1, "a record saved before the outcome field"
    # One function runs every operation of an action: a refused one is corrected by itself only.
    generic = {"plugin_name": "Reports", "function_name": "call_operation"}
    refused = {**generic, "function_arguments": {"operation_id": "updateRow"}, "success": False, "outcome": "failed",
               "function_result": {"error_type": "http_status", "status_code": 400}}
    for operation, left in (("getRow", 1), ("updateRow", 0)):
        assert count([refused, {**generic, "function_arguments": {"operation_id": operation, "code": "A1"},
                                "success": True, "outcome": "returned"}]) == left


def test_the_pages_a_task_names_are_stated_page_by_page(task_of):
    result = task_of.runner._attach_workflow_url_access_result({"reply": "Nothing."}, {
        "requested": True, "enabled": True, "source_review_result": {
            "pages": [], "citations": [],
            "skipped": [{"url": "https://example.test/a", "skip_reason": "robots_disallowed"}],
        },
    })
    (entry,) = result["answer_inputs"]
    assert (entry["input"], entry["outcome"]) == ("url_access", "failed")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
