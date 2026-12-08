#!/usr/bin/env python3
# test_orchestration_native_inventory_continuation.py
"""
Functional test for reading a document action's native inventories to their end.
Version: 1.0.78
Implemented in: 1.0.57
Read-ons that do not repeat a page's chunk text or saved cells added in: 1.0.78

This test ensures that when a document action's model stops after the first page of a selected
document's native inventory (FAA-11, run 17: "30 of 94 native records" when a PDF and a
checklist were selected together), the server reads the rest of that inventory itself through
the same Document Search function and checks, from the cursor the returned pages end with. The
model's function-call limit does not bound those reads; a read that does not continue the
inventory stops them; a reader refusal ends the step as a model read's would. One extraction of
the source bytes serves every page of the step. The real action runner, Semantic Kernel filters
and Document Search plugin run with the model and source services doubled.
"""

import importlib
import json
import logging
from copy import deepcopy

import pytest
from semantic_kernel.contents import AuthorRole, ChatMessageContent

from test_orchestration_document_action_binding import SOURCE, native_action, tool_call
from test_orchestration_harness_routes import modules


__all__ = ["modules", "native_action"]
CHECKLIST = "selected-checklist"
TOTAL = 94
PAGE = 30
PRIVATE = "PRIVATE_NATIVE_RECORD_TEXT"


def native_page(start):
    """A native inventory page shaped as the PDF reader returns it, 30 records at a time."""
    end = min(start + PAGE, TOTAL)
    more = end < TOTAL
    return {
        "section": "all", "total_records": TOTAL, "start_record": start, "fragment_offset": 0,
        "records": [
            {"section": "structure", "id": f"pdf:structure:{index}", "text": f"{PRIVATE} {index}"}
            for index in range(start, end)
        ],
        "source_sha256": "a" * 64, "schema_version": "1.2", "inventory_complete": True,
        "has_more": more, "next_cursor": f"cursor-{end}" if more else None,
        "coverage": "supported native records only; not a rendered or conformance audit",
    }


@pytest.fixture
def paged(native_action, monkeypatch):
    state = native_action
    plugin_module = importlib.import_module("semantic_kernel_plugins.document_search_plugin")
    selection = importlib.import_module("functions_workflow_document_selection")
    state.pages_served = []
    state.page_for = native_page

    def native(**kwargs):
        identifier = kwargs.get("document_id")
        if not selection.selected_source_matches("actor", identifier, state.scope, state.scope_id):
            raise LookupError("The source is outside the bound workspace.")
        cursor = kwargs.get("native_cursor")
        start = int(cursor.split("-", 1)[1]) if cursor else 0
        state.pages_served.append(start)
        state.native_reads.append(("native", deepcopy(kwargs)))
        result = {
            "document": {"id": identifier, "file_name": "selected.pdf", "version": 1},
            "scope": state.scope, "format": "pdf",
            "accessibility_metadata": deepcopy(state.metadata),
            "native_inspection": {"page": state.page_for(start)},
        }
        state.native_payloads.append(result)
        return result

    monkeypatch.setattr(plugin_module, "get_document_accessibility_payload", native)
    state.telemetry = importlib.import_module("functions_appinsights")
    state.logger = logging.getLogger("test.orchestration.native.continuation")
    monkeypatch.setattr(state.telemetry, "get_appinsights_logger", lambda: state.logger)
    state.context.run_id, state.context.turn_id = "native-run", "native-turn"
    return state


def run(state):
    return state.loop.run_until_complete(state.runtime.invoke_action(
        state.action["action_ref"], "Review the PDF against the checklist.", state.context,
        settings=state.settings, user_id="actor", cancel_requested=lambda: False,
        document_sources=[
            {"document_id": SOURCE, "scope": state.scope, "scope_id": state.scope_id,
             "file_name": "selected.pdf"},
            {"document_id": CHECKLIST, "scope": state.scope, "scope_id": state.scope_id,
             "file_name": "checklist.md"},
        ],
        document_source_check=state.check_sources,
        m365_origin={"step_id": "inspect", "run_id": "native-run"},
    ))


def reply(text):
    return ChatMessageContent(role=AuthorRole.ASSISTANT, content=text)


def log_records(caplog, message):
    return [
        record for record in caplog.records
        if getattr(record, "sc_message", None) == f"[ORCHESTRATION_ADAPTERS] {message}"
    ]


def native_pages(result):
    """The native pages among the step's captured invocations: what the answer step reads."""
    pages = []
    for invocation in result["invocations"]:
        if invocation.function_name != "get_document_accessibility_report":
            continue
        value = invocation.result if isinstance(invocation.result, dict) else json.loads(invocation.result)
        pages.append(value["native_inspection"]["page"])
    return pages


def server_entries(state):
    ledger = importlib.import_module("functions_orchestration_turn_ledger").ledger_of(state.context)
    return [entry for entry in ledger.entries(kind="call") if entry["author"] == "server"]


def test_the_server_reads_on_from_a_native_cursor_the_model_left(paged, caplog):
    """FAA-11 turn 1: checklist chunks, one native page, then a reply. The server reads the rest."""
    state = paged
    state.settings["max_auto_invoke_attempts"] = 10
    state.replies = [
        tool_call("retrieve_document_chunks", {"document_id": CHECKLIST}),
        tool_call("get_document_accessibility_report", {"document_id": SOURCE, "native_section": "all"}),
        reply("Partial review of 30 records."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert state.pages_served == [0, 30, 60, 90]
    # The model made two calls and was asked once; the three reads after its reply were the server's.
    assert result["calls"] == 2 and len(state.requests) == 3
    assert not any("native_inventory" in request for request in state.requests)
    server_requests = [kwargs for operation, kwargs in state.native_reads if operation == "native"][1:]
    assert [kwargs["native_cursor"] for kwargs in server_requests] == ["cursor-30", "cursor-60", "cursor-90"]
    assert all(kwargs["native_section"] == "all" and kwargs["document_id"] == SOURCE for kwargs in server_requests)
    # Every page is a captured invocation of the step, so the answer's native coverage is whole.
    audit = importlib.import_module("functions_native_audit")
    chain = audit.native_page_chain_state(native_pages(result))
    assert chain["complete"] is True and chain["returned_records_from_start"] == TOTAL
    assert result["findings"].startswith("Partial review of 30 records.")
    assert result["findings"].endswith(
        'After this reply, the server read the native inventory of "selected.pdf" (section all) '
        "on from record 31: all 94 records are in this step's results."
    )
    read = log_records(caplog, "Native inventory read to its end by the server.")
    assert len(read) == 1
    assert read[0].sc_server_read_count == 3
    assert read[0].sc_model_returned_records_from_start == PAGE
    assert read[0].sc_returned_records_from_start == TOTAL and read[0].sc_total_records == TOTAL
    assert read[0].sc_function_calls_started == 2 and read[0].sc_bound_document_count == 2
    serialized = json.dumps({
        name: value for name, value in read[0].__dict__.items() if name.startswith("sc_")
    }, default=str)
    assert PRIVATE not in serialized and SOURCE not in serialized and "cursor-30" not in serialized
    entries = server_entries(state)
    assert len(entries) == 1
    assert entries[0]["code"] == "native_inventory_read_on" and entries[0]["calls"] == 3
    assert entries[0]["outcome"] == "complete"
    print("Test passed!")


def test_the_model_call_limit_does_not_bound_the_server_reads(paged, caplog):
    state = paged
    state.settings["max_auto_invoke_attempts"] = 2
    state.replies = [
        tool_call("retrieve_document_chunks", {"document_id": CHECKLIST}),
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        reply("Partial review of 30 records."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert result["calls"] == 2
    assert state.pages_served == [0, 30, 60, 90]
    assert len(log_records(caplog, "Native inventory read to its end by the server.")) == 1
    print("Test passed!")


def test_an_inventory_the_model_read_through_is_not_read_again(paged, caplog):
    state = paged
    state.settings["max_auto_invoke_attempts"] = 10
    state.replies = [
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        *[
            tool_call("get_document_accessibility_report", {
                "document_id": SOURCE, "native_cursor": f"cursor-{start}",
            }) for start in (30, 60, 90)
        ],
        reply("Complete review of all 94 records."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert state.pages_served == [0, 30, 60, 90] and result["calls"] == 4
    assert result["findings"] == "Complete review of all 94 records."
    assert not log_records(caplog, "Native inventory read to its end by the server.")
    assert not server_entries(state)
    print("Test passed!")


def test_a_read_on_does_not_repeat_the_page_or_cell_reads_of_the_first_call(paged, caplog):
    """Run 18, NASA-16: each read-on repeated the first call's stored page and saved-cell reads.

    Those reads were returned with the call that asked for them; a read-on continues the
    inventory only, with the first call's other arguments.
    """
    state = paged
    state.settings["max_auto_invoke_attempts"] = 10
    state.replies = [
        tool_call("get_document_accessibility_report", {
            "document_id": SOURCE, "native_section": "all", "sections": "accessibility,style",
            "page_number": 2, "sheet_name": "Budget", "cell_range": "B4:D5",
        }),
        reply("Partial review of 30 records."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        run(state)
    assert state.pages_served == [0, 30, 60, 90]
    first, *server_requests = [kwargs for operation, kwargs in state.native_reads if operation == "native"]
    assert first["page_number"] == 2 and first["cell_range"] == "B4:D5"
    assert [kwargs["native_cursor"] for kwargs in server_requests] == ["cursor-30", "cursor-60", "cursor-90"]
    for kwargs in server_requests:
        assert kwargs["page_number"] is None and kwargs["sheet_name"] is None and kwargs["cell_range"] is None
        assert kwargs["native_section"] == "all" and kwargs["sections"] == "accessibility,style"
    print("Test passed!")


def test_a_single_page_inventory_is_not_read_on(paged, caplog, monkeypatch):
    state = paged
    monkeypatch.setattr(importlib.import_module(__name__), "TOTAL", PAGE)
    state.replies = [
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        reply("Complete review."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert state.pages_served == [0] and result["findings"] == "Complete review."
    assert not server_entries(state)
    print("Test passed!")


def test_a_read_that_does_not_continue_the_inventory_stops_the_reads(paged, caplog):
    state = paged
    state.settings["max_auto_invoke_attempts"] = 10
    # A reader that serves the first page whatever cursor it is given.
    state.page_for = lambda start: native_page(0)
    state.replies = [
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        reply("Partial review of 30 records."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert state.pages_served == [0, 30]
    assert result["findings"].endswith(
        "on from record 31: 30 of 94 records are in this step's results; the rest could not be read."
    )
    stopped = log_records(caplog, "Native inventory read stopped before its end.")
    assert len(stopped) == 1 and stopped[0].sc_outcome == "no_progress"
    assert stopped[0].sc_validation_code == "native_inventory_continuation_stalled"
    assert server_entries(state)[0]["outcome"] == "no_progress"
    print("Test passed!")


def test_a_server_read_the_reader_refuses_ends_the_step_as_a_model_read_would(paged, monkeypatch):
    state = paged
    state.settings["max_auto_invoke_attempts"] = 10
    plugin_module = importlib.import_module("semantic_kernel_plugins.document_search_plugin")
    evidence = importlib.import_module("native_document_evidence")
    serve = plugin_module.get_document_accessibility_payload

    def refuse_cursor(**kwargs):
        if kwargs.get("native_cursor"):
            raise evidence.NativeInspectionRequestError("native_cursor_source_changed", field="native_cursor")
        return serve(**kwargs)

    monkeypatch.setattr(plugin_module, "get_document_accessibility_payload", refuse_cursor)
    state.replies = [
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        reply("Partial review of 30 records."),
    ]
    with pytest.raises(state.runtime.ActionExecutionError) as raised:
        run(state)
    assert raised.value.orchestration_failure_code == "document_action_read_failed"
    # The refusal was not handed to the model as a correction to make.
    assert len(state.requests) == 2
    print("Test passed!")


def test_one_extraction_serves_every_page_of_a_step(modules, monkeypatch):
    inspection = importlib.import_module("functions_native_document_inspection")
    source = b"%PDF-1.7 native inventory fixture"
    digest = inspection.hashlib.sha256(source).hexdigest()
    extractions = []

    def extract(path):
        extractions.append(path)
        return {
            "source_sha256": digest, "native_inspection_status": "complete",
            "native_properties": {
                f"property_{index}": {"state": "present_value", "value": f"value {index}"}
                for index in range(5)
            },
        }, {}

    monkeypatch.setattr(inspection, "extract_pdf_accessibility_metadata", extract)
    document = {"id": "document", "version": 1}
    with inspection.native_extraction_reuse():
        first = inspection.inspect_native_document(document, source, ".pdf", page_size=2)
        first["metadata"]["native_properties"].clear()
        second = inspection.inspect_native_document(
            document, source, ".pdf", page_size=2, cursor=first["page"]["next_cursor"],
        )
    assert len(extractions) == 1
    # Each read has its own copy: a change to one page's metadata is not seen by the next.
    assert len(second["metadata"]["native_properties"]) == 5
    assert [record["id"] for record in second["page"]["records"]] == ["property:property_2", "property:property_3"]
    # Outside the scope every read extracts, as before.
    inspection.inspect_native_document(document, source, ".pdf", page_size=2)
    inspection.inspect_native_document(document, source, ".pdf", page_size=2)
    assert len(extractions) == 3
    print("Test passed!")


def test_chain_state_resumes_from_the_last_page_that_continued_the_chain(modules):
    audit = importlib.import_module("functions_native_audit")
    first, second, third = native_page(0), native_page(30), native_page(60)
    state = audit.native_page_chain_state([first])
    assert state == {
        "complete": False, "returned_records_from_start": 30, "total_records": TOTAL,
        "resume_cursor": "cursor-30", "pages_in_chain": 1,
    }
    # A gap: the page at 60 does not continue a chain that ends at 30.
    state = audit.native_page_chain_state([first, third])
    assert state["returned_records_from_start"] == 30 and state["resume_cursor"] == "cursor-30"
    # The same page twice is one page.
    assert audit.native_page_chain_state([first, deepcopy(first), second])["pages_in_chain"] == 2
    whole = audit.native_page_chain_state([native_page(start) for start in (0, 30, 60, 90)])
    assert whole["complete"] is True and whole["resume_cursor"] is None
    assert whole["returned_records_from_start"] == TOTAL
    assert audit._native_page_chain_progress([first, second]) == (False, 60)
    assert audit._native_page_chain_progress([native_page(start) for start in (0, 30, 60, 90)]) == (True, TOTAL)
    assert audit.native_page_chain_state([])["resume_cursor"] is None
    print("Test passed!")


def test_chain_state_follows_record_fragments(modules):
    audit = importlib.import_module("functions_native_audit")
    base = {"section": "all", "total_records": 2, "source_sha256": "b" * 64, "inventory_complete": True}
    pages = [
        {**base, "start_record": 0, "fragment_offset": 0, "has_more": True, "next_cursor": "f-1",
         "records": [{"id": "r0", "section": "content"}, {
             "id": "r1", "section": "content", "record_fragment": True, "fragment_offset": 0,
             "record_characters": 10, "record_json_fragment": "abcd",
         }]},
    ]
    state = audit.native_page_chain_state(pages)
    assert state["returned_records_from_start"] == 1 and state["resume_cursor"] == "f-1"
    pages.append({**base, "start_record": 1, "fragment_offset": 4, "has_more": False, "next_cursor": None,
                  "records": [{
                      "id": "r1", "section": "content", "record_fragment": True, "fragment_offset": 4,
                      "record_characters": 10, "record_json_fragment": "efghij",
                  }]})
    state = audit.native_page_chain_state(pages)
    assert state["complete"] is True and state["returned_records_from_start"] == 2
    print("Test passed!")
