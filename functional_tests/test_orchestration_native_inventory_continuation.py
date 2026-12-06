#!/usr/bin/env python3
# test_orchestration_native_inventory_continuation.py
"""
Functional test for the native inventory continuation finding of a document action.
Version: 1.0.57
Implemented in: 1.0.57

This test ensures that a document action whose model stops after the first page of a
selected document's native inventory (FAA-11, run 17: "30 of 94 native records" when a PDF
and a checklist were selected together) is handed a typed
``native_inventory_continuation_pending`` finding with each unfinished inventory's resume
cursor, reads the rest, and that a model which reads nothing more after being told, or has
no function call left, ends the step with what was returned and a recorded ceiling finding
rather than a loop. The real action runner, Semantic Kernel filters and Document Search
plugin run with the model and source services doubled.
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
            "native_inspection": {"page": native_page(start)},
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


def test_an_unfollowed_native_cursor_is_returned_and_the_rest_is_read(paged, caplog):
    """FAA-11 turn 1: checklist chunks, one native page, then a reply. Now the rest is read."""
    state = paged
    state.settings["max_auto_invoke_attempts"] = 10
    state.replies = [
        tool_call("retrieve_document_chunks", {"document_id": CHECKLIST}),
        tool_call("get_document_accessibility_report", {"document_id": SOURCE, "native_section": "all"}),
        reply("Partial review of 30 records."),
        tool_call("get_document_accessibility_report", {
            "document_id": SOURCE, "native_section": "all", "native_cursor": "cursor-30",
        }),
        tool_call("get_document_accessibility_report", {
            "document_id": SOURCE, "native_section": "all", "native_cursor": "cursor-60",
        }),
        tool_call("get_document_accessibility_report", {
            "document_id": SOURCE, "native_section": "all", "native_cursor": "cursor-90",
        }),
        reply("Complete review of all 94 records."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert state.pages_served == [0, 30, 60, 90]
    assert result["calls"] == 5
    assert result["findings"] == "Complete review of all 94 records."
    # The finding was handed once, after the reply that left 64 records unread.
    finding_requests = [
        index for index, request in enumerate(state.requests)
        if "native_inventory_continuation_pending" in request
    ]
    first = finding_requests[0]
    assert "Partial review of 30 records." in state.requests[first]
    history = state.requests[first]
    start = history.index('{"finding": {"error_code": "native_inventory_continuation_pending"')
    finding = json.JSONDecoder().raw_decode(history[start:])[0]["finding"]
    assert finding["validation_rule"] == "native_inventory_read_complete"
    assert finding["previous_reply_superseded"] is True
    assert finding["function_calls_remaining"] == 8
    assert finding["unfinished_inventories"] == [{
        "document_id": SOURCE, "native_section": "all", "total_records": TOTAL,
        "returned_records_from_start": PAGE, "pages_read": 1, "native_cursor": "cursor-30",
    }]
    returned = log_records(caplog, "Unfinished native inventory returned to the action.")
    assert len(returned) == 1
    assert returned[0].sc_returned_records_from_start == PAGE
    assert returned[0].sc_total_records == TOTAL
    assert returned[0].sc_bound_document_count == 2
    assert not log_records(caplog, "Native inventory left unfinished by the action.")
    serialized = json.dumps({
        name: value for name, value in returned[0].__dict__.items() if name.startswith("sc_")
    }, default=str)
    assert PRIVATE not in serialized and SOURCE not in serialized and "cursor-30" not in serialized
    print("Test passed!")


def test_a_model_that_reads_nothing_more_is_told_once_and_the_step_keeps_what_was_returned(paged, caplog):
    state = paged
    state.settings["max_auto_invoke_attempts"] = 10
    state.replies = [
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        reply("Partial review of 30 records."),
        reply("Still 30 records."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert state.pages_served == [0]
    assert result["calls"] == 1
    assert result["findings"] == "Still 30 records."
    assert sum("native_inventory_continuation_pending" in request for request in state.requests[-1:]) == 1
    assert len(log_records(caplog, "Unfinished native inventory returned to the action.")) == 1
    stopped = log_records(caplog, "Native inventory left unfinished by the action.")
    assert len(stopped) == 1 and stopped[0].sc_outcome == "no_progress"
    print("Test passed!")


def test_a_reread_of_the_first_page_is_not_progress(paged, caplog):
    state = paged
    state.settings["max_auto_invoke_attempts"] = 10
    state.replies = [
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        reply("Partial review."),
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        reply("Partial review again."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert state.pages_served == [0, 0]
    assert result["findings"] == "Partial review again."
    stopped = log_records(caplog, "Native inventory left unfinished by the action.")
    assert len(stopped) == 1 and stopped[0].sc_outcome == "no_progress"
    print("Test passed!")


def test_no_finding_is_given_when_no_function_call_remains(paged, caplog):
    state = paged
    state.settings["max_auto_invoke_attempts"] = 2
    state.replies = [
        tool_call("retrieve_document_chunks", {"document_id": CHECKLIST}),
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        reply("Partial review of 30 records."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert result["calls"] == 2 and result["findings"] == "Partial review of 30 records."
    assert not any("native_inventory_continuation_pending" in request for request in state.requests)
    stopped = log_records(caplog, "Native inventory left unfinished by the action.")
    assert len(stopped) == 1 and stopped[0].sc_outcome == "function_call_limit"
    print("Test passed!")


def test_a_complete_inventory_is_not_returned(paged, caplog, monkeypatch):
    state = paged
    monkeypatch.setattr(
        importlib.import_module(__name__), "TOTAL", PAGE,
    )
    state.replies = [
        tool_call("get_document_accessibility_report", {"document_id": SOURCE}),
        reply("Complete review."),
    ]
    with caplog.at_level(logging.INFO, logger=state.logger.name):
        result = run(state)
    assert state.pages_served == [0] and result["findings"] == "Complete review."
    assert not any("native_inventory_continuation_pending" in request for request in state.requests)
    assert not log_records(caplog, "Native inventory left unfinished by the action.")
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
