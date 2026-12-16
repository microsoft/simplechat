#!/usr/bin/env python3
# test_orchestration_run15_findings.py
"""
Functional test for the findings of the eleventh orchestration test run.
Version: 1.0.194
Implemented in: 1.0.2
Where a refusal is in the report added in: 1.0.9
A failed search that does not end its step added in: 1.0.19
A thread that could not be read is told from a thread with no run in: 1.0.23
An operation the schema does not name is first given every operation's contract in: 1.0.46
The operation it names is one the schema still lacks (pivot is one from 1.0.55) in: 1.0.55
A waiting turn's mark is the typed wait for every chat-turn wait from: 1.0.194

This test ensures that a calculation author's statement that no program can be written is
checked against the schema and the preparation, that a file refused for its content names
the rule it broke and is not rendered again from the same content, that a web search
failure is classed by the provider's own code, that a planner is told what stood where a
step belongs, and that the records added for the next run reach the log.
"""
import asyncio
import importlib
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.chat_sources import CHAT_SOURCES
from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_plan_revision import (  # noqa: E402
    _approved, _binding, _rule, _step,
)

schema = importlib.import_module("functions_orchestration_schema")
successor = importlib.import_module("functions_orchestration_plan_successor")

HEADERS = {"orders": ["id", "amount"], "payments": ["id", "paid"]}


def _source(*parts):
    """The text of a file of the application, read and closed."""
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


def _judged(said, told=()):
    import functions_orchestration_native_results as native
    from functions_tabular_relational import TabularRelationalError

    try:
        return native._judge_author_statement({"cannot_be_written": said}, HEADERS, told)
    except TabularRelationalError as refuted:
        assert refuted.code == native.STATEMENT_REFUTED
        return refuted.detail["check"], refuted.feedback


def test_an_authors_statement_is_checked_against_the_schema_and_the_preparation():
    print("Testing the check of a calculation author's statement...")
    import functions_orchestration_native_results as native
    from functions_tabular_relational import (
        MAX_RELATIONAL_STEPS, TabularRelationalError, relational_operation_names, relational_program_limits,
    )

    assert set(relational_operation_names()) >= {"join", "filter", "aggregate", "split"}
    assert relational_program_limits()["steps"] == MAX_RELATIONAL_STEPS == 64

    # What the schema or the preparation holds refutes the statement, with the names.
    check, feedback = _judged({"missing": "operation", "name": "join", "reason": "No join."})
    assert check == "statement_operation_exists" and "join" in feedback["operations"]
    check, feedback = _judged({"missing": "column", "name": "orders.amount"})
    assert (check, feedback["datasets"]) == ("statement_column_exists", ["orders"])
    check, feedback = _judged({"missing": "column", "name": "id"})
    assert (check, feedback["datasets"]) == ("statement_column_exists", ["orders", "payments"])
    check, feedback = _judged({"missing": "dataset", "name": "payments"})
    assert check == "statement_dataset_exists"
    # A limit no program of this step has reached is not yet a reason.
    check, feedback = _judged({"missing": "limit", "name": "steps"})
    assert (check, feedback["allowed"]) == ("statement_limit_not_reached", 64)
    check, feedback = _judged({"missing": "limit", "name": "rows"})
    assert check == "statement_limit_unknown" and "steps" in feedback["limits"]
    # A statement that names nothing the server can check says which kinds it may name.
    for said in ({"reason": "It cannot be done."}, "It cannot be done.", {"missing": "magic", "name": "x"},
                 {"missing": "operation", "name": "  "}):
        check, feedback = _judged(said)
        assert check == "statement_names_nothing" and feedback["kinds"] == list(native.STATEMENT_KINDS)

    # What neither holds stands, as the fact that was checked. From 1.0.46 an operation the
    # schema does not name is first answered with every operation's contract, and the
    # statement stands once its author has been given them.
    check, feedback = _judged({"missing": "operation", "name": "fuzzy match"})
    assert check == "statement_operation_unknown" and feedback["statement_stands_when_made_again"] is True
    assert {item["operation"] for item in feedback["operation_contracts"]} == set(relational_operation_names())
    contracts_given = [{"category": native.STATEMENT_REFUTED, "check": "statement_operation_unknown"}]
    assert _judged({"missing": "operation", "name": "fuzzy match"}, contracts_given) == {
        "missing": "operation", "name": "fuzzy match",
    }
    assert _judged({"missing": "column", "name": "tax"}) == {"missing": "column", "name": "tax"}
    assert _judged({"missing": "dataset", "name": "refunds"}) == {"missing": "dataset", "name": "refunds"}
    reached = [{
        "category": "relational_spec_invalid", "check": "schema",
        "location": {"schema_keyword": "maxitems", "schema_path": "steps"},
    }]
    assert _judged({"missing": "limit", "name": "steps"}, reached) == {"missing": "limit", "name": "steps"}

    # A refuted statement is a finding its author is given; one that stands is not.
    refuted = TabularRelationalError(
        native.STATEMENT_REFUTED, detail={"check": "statement_operation_exists"},
        feedback={"operation": "join"},
    )
    assert native._safe_program_correction(refuted)["feedback"] == {"operation": "join"}
    stands = TabularRelationalError(native.PROGRAM_NOT_EXPRESSIBLE, detail={"check": "author_statement"})
    assert native._safe_program_correction(stands) is None
    print("Test passed!")


def test_a_refused_report_names_the_rule_its_content_broke():
    print("Testing the rule a refused report names...")
    office = importlib.import_module("functions_office_file_renderers")
    rendering = importlib.import_module("functions_orchestration_rendering")

    def refused(markdown):
        with pytest.raises(office.OfficeRenderError) as error:
            office.render_prepared_docx(office.PreparedReport(markdown, content_format="markdown"))
        return error.value.detail

    uneven = refused("<table><tr><td>1</td><td>2</td></tr><tr><td>PRIVATE</td></tr></table>")
    # From 1.0.9 a refusal also says where it is: the top-level block, counted from 1.
    assert uneven == {
        "rule": "table_rows_differ_in_cell_count", "row_count": 2, "cells_in_first_row": 2,
        "cell_counts_found": [1, 2], "block_number": 1, "block_tag": "table",
    }
    assert refused("Text <!-- note --> more")["rule"] == "comment_or_declaration_in_markup"
    assert refused("<details>PRIVATE</details>") == {
        "rule": "tag_not_supported", "tag": "details", "block_number": 1,
    }
    assert refused("[here](ftp://example.test/file)")["rule"] == "link_scheme_not_supported"
    assert refused("![chart](missing.png)")["rule"] == "image_that_was_not_supplied"
    assert refused("[top](#nowhere)")["rule"] == "link_to_a_place_the_file_does_not_have"
    # A report that breaks no rule still renders, and a PDF is checked by the same rules.
    table = "# Title\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"
    assert office.render_prepared_docx(office.PreparedReport(table, content_format="markdown")).output_format == "docx"
    with pytest.raises(office.OfficeRenderError) as error:
        office.render_prepared_pdf(office.PreparedReport("<details>x</details>", content_format="markdown"))
    assert error.value.detail["rule"] == "tag_not_supported"

    # What is kept of a refusal: its rule, names and counts. Text is dropped.
    kept = rendering.closed_render_refusal({
        "rule": "table_rows_differ_in_cell_count", "row_count": 2, "cell_counts_found": [1, 2],
        "text": "a sentence of the content", "nested": {"x": 1}, "tags": ["td", "two words"],
    })
    assert kept == {"rule": "table_rows_differ_in_cell_count", "row_count": 2, "cell_counts_found": [1, 2]}
    assert rendering.closed_render_refusal({"rule": "two words"}) is None
    assert rendering.closed_render_refusal(None) is None
    # It crosses the failure boundary with the step, and nothing else does.
    saved = schema.safe_failure({
        "code": "step_failed", "repeats_on_retry": True, "render_refusal": {**kept, "note": {"x": 1}},
        "private": "PRIVATE",
    })
    assert saved["render_refusal"] == kept and "private" not in saved
    assert "render_refusal" not in schema.safe_failure({"code": "step_failed", "render_refusal": {"rule": 3}})
    print("Test passed!")


def _report_plan():
    plan = _approved()
    plan["deliverables"].append({
        "id": "report", "kind": "file", "format": "docx", "requested": "explicit", "status": "planned",
        "description": "A Word report.",
    })
    plan["steps"].append(_step("render_report", "render_file", role="render", delivers=["report"], outputs=[], inputs={
        "source": {"allow_partial": False, "binding": _binding("answer", "answer")},
    }, arguments={"file_name": "Report.docx", "output_format": "docx", "profile": "narrative_report_v1"}))
    return plan


def _report_revision():
    refusal = {"rule": "table_rows_differ_in_cell_count", "row_count": 4, "cell_counts_found": [2, 3]}
    record = {
        "id": "run-2", "status": "failed", "attempt_index": 1,
        "seeds": {"document_ids": ["doc-orders", "doc-payments", "doc-policy"]},
        "plan": _report_plan(),
        "execution_steps": [
            {"step_id": "find_policy", "capability_id": "document_search", "status": "completed"},
            {"step_id": "overpayments", "capability_id": "tabular_analyze", "status": "completed"},
            {"step_id": "answer", "capability_id": "compose", "status": "completed"},
            {"step_id": "render_workbook", "capability_id": "render_file", "status": "completed"},
            {"step_id": "render_report", "capability_id": "render_file", "status": "failed", "failure": {
                "code": "step_failed", "repeats_on_retry": True, "render_refusal": refusal,
            }},
        ],
    }
    kept = {"find_policy", "overpayments", "answer"}
    finding = {
        "author": "content", "code": successor.RENDER_CONTENT_REFUSED, "rule": refusal["rule"],
        "detail": {
            "the_file_was_refused_for_the_content_it_was_given": refusal,
            "content_written_by_steps": successor.refused_content_producers(record["plan"], "render_report"),
        },
    }
    return successor.PlanRevision(
        record, record["execution_steps"], kept, findings={"render_report": finding},
        round_number=1, round_limit=2,
    ), record


def test_refused_content_is_not_rendered_again_as_it_stands():
    print("Testing that refused content is written again before it is rendered...")
    revision, record = _report_revision()
    assert successor.refused_content_producers(record["plan"], "render_report") == ["answer"]
    assert successor.refused_renders(record["plan"], revision.rows) == [
        ("render_report", "docx", ["answer"], "table_rows_differ_in_cell_count"),
    ]
    # The planner is given the rule and which step wrote the content.
    failed = revision.context()["failed_steps"]
    assert [item["step_id"] for item in failed] == ["render_report"]
    shown = failed[0]["finding"]
    assert (shown["author"], shown["code"], shown["rule"]) == (
        "content", "file_content_refused", "table_rows_differ_in_cell_count",
    )
    assert shown["detail"]["content_written_by_steps"] == ["answer"]

    workbook = _step("render_workbook_v2", "render_file", role="render", delivers=["workbook"], outputs=[], inputs={
        "source": {"allow_partial": False, "binding": _binding("overpayments", "records")},
    }, arguments={"file_name": "Overpaid.xlsx", "output_format": "xlsx", "profile": "tabular_records_v1"})

    def plan(*new):
        value = _report_plan()
        value["steps"] = [step for step in value["steps"] if step["step_id"] in revision.kept] + [workbook, *new]
        return value

    def report(reads):
        return _step("render_report_v2", "render_file", role="render", delivers=["report"], outputs=[], inputs={
            "source": {"allow_partial": False, "binding": _binding(reads, "answer")},
        }, arguments={"file_name": "Report.docx", "output_format": "docx", "profile": "narrative_report_v1"})

    # The file step under a new name, reading the content that was refused: refused.
    refused = _rule(lambda: revision.check(plan(report("answer"))))
    assert refused.rule == "refused_content_rendered_again"
    assert refused.feedback["file_steps_that_read_refused_content"] == [{
        "file_step": "render_report_v2", "format": "docx", "reads_the_refused_content_of": ["answer"],
        "refused_for": "table_rows_differ_in_cell_count",
    }]
    # The content written again by a step that runs now, and the file made from that.
    rewritten = _step("report_content_v2", "compose", inputs={
        "draft": {"allow_partial": False, "binding": _binding("answer", "answer")},
    }, arguments={"instruction": "Write the report with every table row the same width.",
                  "knowledge_basis": "sources"})
    revision.check(plan(rewritten, report("report_content_v2")))
    # Another format of the same content was not refused, so it may be made.
    pdf = _step("render_pdf_v2", "render_file", role="render", delivers=["report"], outputs=[], inputs={
        "source": {"allow_partial": False, "binding": _binding("answer", "answer")},
    }, arguments={"file_name": "Report.pdf", "output_format": "pdf", "profile": "narrative_report_v1"})
    try:
        revision.check(plan(pdf))
    except schema.PlanValidationError as other:
        assert other.rule != "refused_content_rendered_again"
    print("Test passed!")


def test_a_web_search_failure_is_classed_by_the_providers_own_code():
    print("Testing the web search failure classes...")
    adapters = importlib.import_module("functions_orchestration_adapters")
    results = importlib.import_module("functions_web_search_results")
    runtime = importlib.import_module("foundry_agent_runtime")

    def failure(**facts):
        return adapters._web_search_failure({"success": False, "status": "unexpected_error", **facts})

    limited = failure(provider_code="rate_limit_exceeded")
    assert limited["code"] == "provider_rate_limited" and schema.failure_is_transient(limited)
    assert schema.transient_retry_wait_seconds(limited, 1.5) == schema.RATE_LIMIT_RETRY_WAIT_SECONDS == 60
    assert schema.transient_retry_wait_seconds(schema.build_failure("provider_http_error", provider_status=429), 1.5) == 60
    refused = failure(provider_code="invalid_prompt")
    assert refused["code"] == "provider_request_refused" and refused["repeats_on_retry"] is True
    assert not schema.failure_is_transient(refused)
    for facts in ({}, {"provider_code": "server_error"}, {"provider_code": "something_new"}):
        other = failure(**facts)
        assert other["code"] == "provider_failed" and schema.failure_is_transient(other)
        assert schema.transient_retry_wait_seconds(other, 1.5) == 1.5
    assert failure(provider_status=503)["code"] == "provider_http_error"

    # The code is read from the provider's run record, as a name, and carried on the error.
    class Run:
        def __init__(self, code, status="failed"):
            self.last_error = type("E", (), {"code": code, "message": "PRIVATE sentence"})()
            self.status, self.incomplete_details = status, None

    class Runs:
        def __init__(self, *runs):
            self.runs, self.asked = runs, None

        def list(self, *, thread_id, limit, order):
            self.asked = (thread_id, limit, order)

            async def items():
                for run in self.runs:
                    yield run
            return items()

    class Unreadable:
        def list(self, **_kwargs):
            async def items():
                raise ConnectionResetError("PRIVATE provider text")
                yield
            return items()

    def codes(runs, thread):
        return runtime._run_error_codes(asyncio.run(runtime._read_latest_run(runs, thread))[1])

    thread = "thread-1"
    runs = Runs(Run("rate_limit_exceeded"))
    read, latest = asyncio.run(runtime._read_latest_run(runs, thread))
    assert read is True and runtime._run_error_codes(latest) == {"code": "rate_limit_exceeded", "status": "failed"}
    assert runs.asked == ("thread-1", 1, "desc")
    assert codes(Runs(Run("A sentence, not a code.")), thread) == {"status": "failed"}
    assert runtime._run_error_codes(None) is None
    # A thread read with no run is told from one that could not be read (from 1.0.23): only
    # the first can prove that a failed invocation started no run.
    assert asyncio.run(runtime._read_latest_run(Runs(), thread)) == (True, None)
    assert asyncio.run(runtime._read_latest_run(Unreadable(), thread)) == (False, None)
    assert asyncio.run(runtime._read_latest_run(runs, None)) == (False, None)
    assert asyncio.run(runtime._read_latest_run(runs, "")) == (False, None)
    assert asyncio.run(runtime._read_latest_run(object(), thread)) == (False, None)

    error = RuntimeError("Run failed with status: failed")
    error.provider_run_error = {"code": "rate_limit_exceeded", "status": "failed"}
    wrapped = RuntimeError("outer")
    wrapped.__cause__ = error
    assert results.describe_web_search_exception(wrapped)["provider_code"] == "rate_limit_exceeded"
    assert results.describe_web_search_exception(RuntimeError("x"))["provider_code"] is None

    # A research step is told what the provider said about the search that failed, whether
    # the search ended by returning or by raising, and classes its failure as a search step does.
    chats = CHAT_SOURCES.read_text(encoding="utf-8")
    research = chats[chats.index("def perform_research_web_searches("):chats.index("def perform_web_search(")]
    # A search that raised still carries what the provider said. One that returned failed no
    # longer ends the step (from 1.0.19): its codes go with its result, and only a failure the
    # capture recorded ends the step there. A Web IQ discovery that cannot run at all within
    # the search budget is still refused before any search, as before.
    searches = research[research.index("for query_index, query_item in enumerate(planned_queries"):]
    assert searches.count(".web_search_run = web_search_runs[-1]") == 1
    assert "invocation_capture.require_valid()" in searches and "invocation_capture.refuse()" not in searches
    assert research.count("invocation_capture.refuse()") == 1
    assert "'status', 'provider_status', 'provider_code', 'provider_timeout'," in searches
    adapter = _source("functions_orchestration_adapters.py")
    step = adapter[adapter.index("def run_deep_research("):]
    assert "run = getattr(exc, 'web_search_run', None)" in step and "failure = _web_search_failure(run)" in step
    print("Test passed!")


def test_a_planner_is_told_what_stood_where_a_step_belongs():
    print("Testing the finding for a plan step that is not an object...")
    assert schema._misplaced_step_fields(["a"], set()) == {"step_type_invalid": True, "step_value_kind": "array"}
    assert schema._misplaced_step_fields("search", set())["step_value_kind"] == "string"
    source = _source("functions_orchestration_schema.py")
    assert "'step_is_not_an_object': True" in source and "'step_value_kind'" in source
    print("Test passed!")


def test_the_records_added_for_the_next_run_reach_the_log():
    print("Testing the log fields added for the next run...")
    telemetry = importlib.import_module("functions_appinsights")
    context = importlib.import_module("functions_orchestration_context")

    kept = telemetry._build_logger_extra("A record.", {
        "statement_kind": "operation", "statement_check": "statement_operation_exists",
        "render_rule": "table_rows_differ_in_cell_count", "provider_code": "rate_limit_exceeded",
        "search_status": "unexpected_error", "context_change": "message_changed",
        "message_role": "assistant", "step_value_kind": "array",
    })
    for name, value in (
        ("sc_statement_kind", "operation"), ("sc_statement_check", "statement_operation_exists"),
        ("sc_render_rule", "table_rows_differ_in_cell_count"), ("sc_provider_code", "rate_limit_exceeded"),
        ("sc_search_status", "unexpected_error"), ("sc_context_change", "message_changed"),
        ("sc_message_role", "assistant"), ("sc_step_value_kind", "array"),
    ):
        assert kept[name] == value, name
    dropped = telemetry._build_logger_extra("A record.", {"render_rule": "PRIVATE sentence here"})
    assert "sc_render_rule" not in dropped

    changed = context.ConversationContextError("Conversation context changed.", reason="message_changed", role="assistant")
    outer = RuntimeError("wrapped")
    outer.__cause__ = changed
    assert context.conversation_context_log_fields(outer) == {
        "context_change": "message_changed", "message_role": "assistant",
    }
    assert context.conversation_context_log_fields(RuntimeError("other")) == {}
    assert context.conversation_context_log_fields(context.ConversationContextError("plain")) == {}
    print("Test passed!")


def test_a_turn_that_stopped_for_a_form_is_recorded_as_waiting():
    print("Testing the record of a turn that waits on a form...")
    retry = importlib.import_module("functions_chat_retry")
    person_wait = importlib.import_module("functions_person_wait")
    # From 1.0.194 the mark is the typed wait, for every wait a chat turn can stop for.
    assert retry.WAITING_ON == ("user_input", "action_credentials", "action_recovery")
    store = retry.ChatAttemptStore.__new__(retry.ChatAttemptStore)
    store.submission_id = "submission-1"
    wait = person_wait.build_person_wait(
        "user_input", subject_type="chat_turn", subject_id="m1", request_id="input_1",
    )
    waiting = store._attempt_metadata({
        "state": "interrupted", "waiting_on": "user_input", "waiting": wait, "user_message_id": "m1",
    })
    assert (waiting["state"], waiting["waiting_on"], waiting["waiting"]) == ("interrupted", "user_input", wait)
    assert "waiting_on" not in store._attempt_metadata({"state": "interrupted", "user_message_id": "m1"})
    assert "waiting" not in store._attempt_metadata({"state": "interrupted", "waiting": {"kind": "user_input"}})
    with pytest.raises(ValueError):
        store.finish_without_reply("interrupted", waiting={"kind": "other"})
    # The mark is the current record's: an earlier state of the question does not keep it.
    retry_source = _source("functions_chat_retry.py")
    assert "if key not in ('waiting_on', 'waiting')" in retry_source

    page = _source("..", "v2_ui", "src", "lib", "chatRetryAttempts.ts")
    assert "CHAT_TURN_WAIT_KINDS.includes(attempt.waiting_on as PersonWaitKind)" in page
    answer = _source("route_backend_user_input.py")
    assert '"timestamp": saved_at.replace(tzinfo=None).isoformat()' in answer
    assert "AGENT_EMPTY_REPLY_NOTE" in answer
    print("Test passed!")


if __name__ == "__main__":
    tests = [
        test_an_authors_statement_is_checked_against_the_schema_and_the_preparation,
        test_a_refused_report_names_the_rule_its_content_broke,
        test_refused_content_is_not_rendered_again_as_it_stands,
        test_a_web_search_failure_is_classed_by_the_providers_own_code,
        test_a_planner_is_told_what_stood_where_a_step_belongs,
        test_the_records_added_for_the_next_run_reach_the_log,
        test_a_turn_that_stopped_for_a_form_is_recorded_as_waiting,
    ]
    success = True
    for test in tests:
        try:
            test()
        except Exception as error:
            print(f"Test failed: {error}")
            import traceback
            traceback.print_exc()
            success = False
    sys.exit(0 if success else 1)
