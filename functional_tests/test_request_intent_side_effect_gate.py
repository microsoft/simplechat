#!/usr/bin/env python3
# test_request_intent_side_effect_gate.py
"""
Functional test for the chat turn's request-intent record (request-intent-v2).
Version: 1.0.413
Implemented in: 0.261.493; rewritten in 1.0.413

This test ensures that one strict-schema read decides the files a chat turn owes and the
background run it asks for, that the read is repeated once and then leaves the record
unavailable (no file, no run), that the record covers none, one, several, forbidden, carried
and overridden requests, that it is bound to one exact message across threads and collected
once, that the keyword detectors answer from it on a chat turn, and that the chat routes'
file steps call no keyword detector.
"""

import ast
import json
import os
import sys
import threading
import types

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.chat_sources import APP_ROOT
from test_support.versioning import assert_app_version_at_least  # noqa: E402

if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import functions_request_intent as request_intent  # noqa: E402
from functions_generated_file_exports import (  # noqa: E402
    get_requested_artifact_formats,
    get_requested_generated_file_format,
)
from functions_tabular_orchestration import (  # noqa: E402
    get_tabular_generated_output_formats,
    question_requests_tabular_exhaustive_row_output,
    question_requests_tabular_generated_output,
    question_requests_tabular_hierarchical_analysis,
)

FILE = request_intent.ACTION_FILE_EXPORT
BACKGROUND = request_intent.ACTION_BACKGROUND_RUN
ALLOWED = request_intent.PERMISSION_ALLOWED
WITHHELD = request_intent.PERMISSION_WITHHELD
NO_RUN = {"full_export": False, "full_analysis": False, "per_row_output": False, "forbidden": False}


def answer(files=(), continues=False, forbids=False, **background):
    """A read's answer as the model returns it."""
    return {
        "file_request": {
            "files": [{"format": fmt, "format_named": named} for fmt, named in files],
            "continues_previous_file_request": continues,
            "forbids_files": forbids,
        },
        "background_run": {**NO_RUN, **background},
    }


def make_model(*replies, calls=None):
    """A stand-in for chat.completions.create returning each reply in turn."""
    queue = list(replies)

    def create_completion(**kwargs):
        if calls is not None:
            calls.append(kwargs)
        reply = queue.pop(0) if queue else None
        if isinstance(reply, Exception):
            raise reply
        content = json.dumps(reply) if isinstance(reply, dict) else reply
        message = types.SimpleNamespace(content=content)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])
    return create_completion


def record(message, *replies, suppressed=()):
    read = request_intent.read_request_intent(make_model(*replies), "test-model", message)
    return request_intent.build_request_intent_record(message, read, suppressed)


def reset():
    request_intent.bind_request_intent(None)
    request_intent._turn_decisions.clear()


def test_the_read_is_one_strict_schema_call():
    calls = []
    request_intent.read_request_intent(
        make_model(answer([("csv", True)]), calls=calls), "test-model", "Put the exceptions in a CSV.",
        prior_assistant_text="Which columns should the CSV include?",
        prior_file_outcome={"owed_file_format": "csv", "file_created": False},
    )
    assert len(calls) == 1
    response_format = calls[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["schema"] is request_intent.REQUEST_INTENT_SCHEMA
    prompt = calls[0]["messages"][1]["content"]
    assert "Which columns should the CSV include?" in prompt
    assert '"owed_file_format": "csv"' in prompt and '"file_created": false' in prompt
    assert prompt.endswith("Latest user message:\nPut the exceptions in a CSV.")
    # The formats offered are a closed list.
    file_schema = request_intent.REQUEST_INTENT_SCHEMA["properties"]["file_request"]
    assert file_schema["properties"]["files"]["items"]["properties"]["format"]["enum"] == [
        "csv", "json", "xml", "md", "docx", "pdf",
    ]


def test_a_failed_read_is_repeated_once_then_unavailable():
    calls = []
    read = request_intent.read_request_intent(
        make_model(RuntimeError("timeout"), answer([("pdf", True)]), calls=calls), "m", "Make a PDF.",
    )
    assert len(calls) == 2 and read["file_request"]["files"] == [{"format": "pdf", "format_named": True}]

    calls = []
    unreadable = {"file_request": {"files": [{"format": "xlsx", "format_named": True}]}}
    read = request_intent.read_request_intent(
        make_model(unreadable, "not json", calls=calls), "m", "Make a spreadsheet.",
    )
    assert len(calls) == 2 and read is None
    decision = request_intent.build_request_intent_record("Make a spreadsheet.", read)
    assert decision["status"] == request_intent.STATUS_UNAVAILABLE
    assert request_intent.owed_files(decision) == [] and decision["background_kinds"] == []
    assert decision["permissions"] == {FILE: WITHHELD, BACKGROUND: WITHHELD}
    assert decision["sources"] == {FILE: "unavailable", BACKGROUND: "unavailable"}
    # No model: the record is unavailable without a call.
    assert request_intent.read_request_intent(None, "m", "Make a PDF.") is None


def test_the_record_for_each_kind_of_request():
    none = record("What changed last week?", answer())
    assert none["status"] == "answered" and request_intent.owed_files(none) == []
    assert none["permissions"] == {FILE: WITHHELD, BACKGROUND: WITHHELD}
    assert request_intent.build_request_intent_system_message(none) is None

    one = record("Put the exceptions in a CSV so the engineer can review them.", answer([("csv", True)]))
    assert request_intent.owed_files(one) == ["csv"] and one["permissions"][FILE] == ALLOWED

    several = record(
        "Create a Word case memo, an evidence-register CSV, and a PDF review pack.",
        answer([("docx", True), ("csv", True), ("pdf", True), ("csv", True)]),
    )
    assert request_intent.owed_files(several) == ["docx", "csv", "pdf"]

    unnamed = record("Export the planning table.", answer([("csv", False)], full_export=True))
    assert unnamed["files"] == [{"format": "csv", "format_named": False}]
    assert unnamed["background_kinds"] == ["full_export"] and unnamed["permissions"][BACKGROUND] == ALLOWED

    markdown = record("Give me that as a Markdown file.", answer([("md", True)]))
    assert request_intent.requested_file_formats(markdown) == ["md"]
    assert request_intent.owed_files(markdown) == []

    forbidden = record(
        "Do not create files or run anything in the background; analyze every row here.",
        answer(forbids=True, forbidden=True),
    )
    assert forbidden["permissions"] == {FILE: WITHHELD, BACKGROUND: WITHHELD}
    note = request_intent.build_request_intent_system_message(forbidden)["content"]
    assert "No file will be created" in note and "No background" in note

    carried = record("Each row is one alarm; columns time and severity.", answer([("csv", False)], continues=True))
    assert carried["continues_previous_file_request"] is True and request_intent.owed_files(carried) == ["csv"]

    overridden = record(
        "Export every row to CSV.", answer([("csv", True)], full_export=True), suppressed={FILE, BACKGROUND},
    )
    assert request_intent.owed_files(overridden) == [] and overridden["background_kinds"] == []
    assert overridden["sources"] == {FILE: "user_override", BACKGROUND: "user_override"}
    assert overridden["requested_files"] == [{"format": "csv", "format_named": True}]


def test_the_record_is_collected_once_and_bound_to_one_message():
    reset()
    calls = []
    message = "Put the exceptions in a CSV so the engineer can review them."
    read = request_intent.start_request_intent_read(
        make_model(answer([("csv", True)]), calls=calls), "m", message,
    )
    request_intent.bind_request_intent(read, conversation_id="conv-1")
    results = {}

    def worker():
        # A new thread starts with an empty context: the turn registry answers.
        results["context_only"] = request_intent.current_request_intent(message)
        results["with_conversation"] = request_intent.owed_files(
            request_intent.current_request_intent(message, conversation_id="conv-1")
        )
        results["other_conversation"] = request_intent.current_request_intent(message, conversation_id="conv-2")

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert results == {"context_only": None, "with_conversation": ["csv"], "other_conversation": None}
    assert request_intent.owed_files(request_intent.current_request_intent(message)) == ["csv"]
    assert len(calls) == 1
    # Another message in the same conversation has no record.
    assert request_intent.current_request_intent("Summarize this as a PDF", conversation_id="conv-1") is None
    reset()


def test_detectors_answer_from_the_record_on_a_chat_turn():
    reset()
    # The patterns read this CSV request as a whole-dataset export run.
    message = "Put the exceptions in a CSV so the engineer can review them."
    assert question_requests_tabular_generated_output(message) is True
    decision = record(message, answer([("csv", True)]))
    request_intent.bind_request_intent(decision, conversation_id="conv-1")
    assert get_requested_artifact_formats(message) == ["csv"]
    assert question_requests_tabular_generated_output(message) is False
    assert question_requests_tabular_hierarchical_analysis(message) is False
    assert question_requests_tabular_exhaustive_row_output(message) is False

    # The patterns find nothing in this request; the record owes a CSV and a full export.
    unnamed = "Export the planning table."
    assert get_requested_artifact_formats(unnamed) == []
    request_intent.bind_request_intent(record(unnamed, answer([("csv", False)], full_export=True)), "conv-1")
    assert get_tabular_generated_output_formats(unnamed) == ["csv"]
    assert question_requests_tabular_generated_output(unnamed) is True

    # The patterns write a PDF for this request and tell the turn it owes a CSV.
    mixed = "Use the approved Word template and make a PDF and exception CSV."
    assert get_requested_generated_file_format(mixed) == "pdf"
    request_intent.bind_request_intent(record(mixed, answer([("pdf", True), ("csv", True)])), "conv-1")
    assert get_requested_artifact_formats(mixed) == ["pdf", "csv"]

    # An unavailable read owes nothing, whatever the wording.
    request_intent.bind_request_intent(record(message, "x", "y"), "conv-1")
    assert get_requested_artifact_formats(message) == []
    assert question_requests_tabular_generated_output(message) is False
    reset()
    # With no record (a workflow step's prompt), the patterns still answer.
    assert get_requested_artifact_formats(message) == ["csv"]


def test_entry_points_enforce_the_record():
    reset()
    message = "Analyze every row here; no files."
    request_intent.bind_request_intent(record(message, answer(forbids=True)), conversation_id="conv-1")
    try:
        request_intent.enforce_action_permitted(message, FILE, conversation_id="conv-1")
    except request_intent.RequestIntentWithheldError as exc:
        assert exc.action == FILE
    else:
        raise AssertionError("A forbidden file was not stopped.")
    # No record means no enforcement: workflows and other callers are unaffected.
    request_intent.enforce_action_permitted("Export all rows to CSV", BACKGROUND, conversation_id="conv-9")
    reset()


def test_the_saved_record_restores_for_a_form_continuation():
    message = "Create a Word case memo and an evidence-register CSV."
    decision = record(message, answer([("docx", True), ("csv", True)]))
    saved = request_intent.summarize_request_intent(decision)
    assert "message_key" not in saved and saved["contract_version"] == "request-intent-v2"
    assert json.loads(json.dumps(saved)) == saved
    restored = request_intent.restore_request_intent(message, saved)
    assert request_intent.owed_files(restored) == ["docx", "csv"]
    assert restored["message_key"] == request_intent.request_intent_message_key(message)
    # A record of another contract is not read as this one.
    assert request_intent.restore_request_intent(message, {"contract_version": "request-intent-v1"}) is None


DETECTORS = {
    "get_requested_artifact_formats", "get_requested_generated_file_format",
    "get_requested_generated_file_formats", "get_requested_structured_artifact_format",
    "get_requested_structured_artifact_formats", "get_tabular_generated_output_format",
    "get_tabular_generated_output_formats", "assistant_table_export_requested",
    "resolve_pending_generated_file_format", "question_requests_tabular_generated_output",
    "question_requests_tabular_hierarchical_analysis", "question_requests_tabular_exhaustive_row_output",
    "nominate_side_effect_actions", "explicit_side_effect_opt_out",
}
CHAT_FILE_STEPS = {
    "chat_api", "chat_stream_api", "start_chat_turn_request_intent", "chat_turn_owed_files",
    "chat_turn_file_guidance", "publish_owed_files", "maybe_create_generated_file_output",
    "maybe_create_assistant_file_generated_output", "resolve_owed_file_outcome",
    "finalize_resumed_agent_reply",
}


def test_chat_file_steps_call_no_keyword_detector():
    tree = ast.parse((APP_ROOT / "route_backend_chats.py").read_text(encoding="utf-8"))
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in CHAT_FILE_STEPS:
            found[node.name] = sorted({
                call.func.id for call in ast.walk(node)
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id in DETECTORS
            })
    assert set(found) == CHAT_FILE_STEPS, CHAT_FILE_STEPS - set(found)
    assert all(not calls for calls in found.values()), found
    request_intent_source = (APP_ROOT / "functions_request_intent.py").read_text(encoding="utf-8")
    assert "re.compile" not in request_intent_source
    settings_source = (APP_ROOT / "functions_settings.py").read_text(encoding="utf-8")
    assert "'request_intent_check_mode':" not in settings_source


if __name__ == "__main__":
    assert_app_version_at_least("1.0.413")
    tests = [
        test_the_read_is_one_strict_schema_call,
        test_a_failed_read_is_repeated_once_then_unavailable,
        test_the_record_for_each_kind_of_request,
        test_the_record_is_collected_once_and_bound_to_one_message,
        test_detectors_answer_from_the_record_on_a_chat_turn,
        test_entry_points_enforce_the_record,
        test_the_saved_record_restores_for_a_form_continuation,
        test_chat_file_steps_call_no_keyword_detector,
    ]
    failures = 0
    for test in tests:
        try:
            print(f"Running {test.__name__}...")
            test()
            print("  passed")
        except Exception as exc:
            failures += 1
            print(f"  FAILED {test.__name__}: {exc}")
            import traceback
            traceback.print_exc()
    print(f"{len(tests) - failures}/{len(tests)} tests passed")
    sys.exit(0 if failures == 0 else 1)
