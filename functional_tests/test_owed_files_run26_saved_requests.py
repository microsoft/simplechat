#!/usr/bin/env python3
# test_owed_files_run26_saved_requests.py
"""
Functional test for the files a chat turn owes, on the run 26 requests.
Version: 1.0.332
Implemented in: 1.0.332

Run 26 had four turns that asked for files: NASA-02 turn 3 (chat route, agent mode) and
FEMA-02 turn 3, TRE-15 turn 2 and OIG-10 turn 3 (orchestration). The request texts are the
test cases' own; the reply and its rows are invented here. Before 1.0.332 a chat turn's files
started from keyword patterns on the request: the turn was told it owed the first of CSV, JSON
and XML, and wrote the first of CSV, DOCX and PDF, so a request for "a PDF and exception CSV"
was told CSV and wrote a PDF, and "Export the planning table." owed nothing.

This test ensures, for each request sent through the chat route, that:
- before: the patterns' owed format, written format and count, as the run's code had them;
- after: with the request-intent record the read returns bound for the turn, the route's
  owed-file step writes every owed file, in order, with the real export code, and the saved
  outcome has one entry per owed file, each made;
- the owed format and the written formats are the same list.
"""

import ast
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "application" / "single_app"
for path in (APP_DIR, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

from agent_interaction_contracts import REPLY_NO_FILE_NOTE  # noqa: E402
import functions_generated_file_exports as exports  # noqa: E402
import functions_request_intent as request_intent  # noqa: E402
from functions_assistant_table_exports import has_generated_tabular_csv_output  # noqa: E402
from functions_tabular_orchestration import get_tabular_generated_output_format  # noqa: E402

ROUTE_FILE = APP_DIR / "route_backend_chats.py"
CONVERSATION_ID = "conversation-run26"
REPLY = (
    "Here are the exceptions.\n\n| item | status |\n|---|---|\n| EX-1 | open |\n| EX-2 | closed |"
)
# The request, the patterns' (owed, written) formats before 1.0.332, and the read's answer.
CASES = {
    "NASA-02 t3": (
        "Put the exceptions in a CSV so the engineer can review them.",
        ("csv", "csv"),
        [("csv", True)],
    ),
    "FEMA-02 t3": (
        "Export the planning table.",
        (None, None),
        [("csv", False)],
    ),
    "TRE-15 t2": (
        "Use the approved Word template and make a PDF and exception CSV.",
        ("csv", "pdf"),
        [("pdf", True), ("csv", True)],
    ),
    "OIG-10 t3": (
        "Create a Word case memo, an evidence-register CSV, and a PDF review pack.",
        ("csv", "docx"),
        [("docx", True), ("csv", True), ("pdf", True)],
    ),
}
ROUTE_NAMES = {
    "publish_owed_files", "maybe_create_generated_file_output", "resolve_owed_file_outcome",
    "owed_files_not_made", "note_owed_file_not_made", "chat_turn_owed_files",
    "_generated_output_failed", "_generated_output_attached", "_generated_output_pending",
}


class _Response:
    def __init__(self, payload):
        self.choices = [type("Choice", (), {"message": type("Message", (), {"content": json.dumps(payload)})()})()]


def _read_answer(files):
    return {
        "file_request": {
            "files": [{"format": fmt, "format_named": named} for fmt, named in files],
            "continues_previous_file_request": False, "forbids_files": False,
        },
        "background_run": {"full_export": False, "full_analysis": False, "per_row_output": False, "forbidden": False},
    }


def _route():
    uploads = []

    def upload(**kwargs):
        uploads.append(kwargs)
        return {"message": {"id": f"artifact-{len(uploads)}", "file_name": kwargs["file_name"]}}

    namespace = {
        "logging": logging,
        "REPLY_NO_FILE_NOTE": REPLY_NO_FILE_NOTE,
        "ACTION_FILE_EXPORT": request_intent.ACTION_FILE_EXPORT,
        "action_withheld": request_intent.action_withheld,
        "current_request_intent": request_intent.current_request_intent,
        "owed_files": request_intent.owed_files,
        "RequestIntentWithheldError": request_intent.RequestIntentWithheldError,
        "MixedSourceCancellationError": type("MixedSourceCancellationError", (Exception,), {}),
        "raise_if_mixed_source_cancelled": lambda *args, **kwargs: None,
        "maybe_create_assistant_file_generated_output": lambda **kwargs: None,
        "get_current_user_id": lambda: "owner",
        "_has_generated_tabular_csv_output": has_generated_tabular_csv_output,
        "has_generated_file_output": exports.has_generated_file_output,
        "build_generated_file_export": exports.build_generated_file_export,
        "build_generated_file_artifact_metadata": exports.build_generated_file_artifact_metadata,
        "_safe_int": lambda value, default=0: int(value) if str(value or "").isdigit() else default,
        "get_settings": lambda: {},
        "_build_tabular_generated_output_row_batches": lambda rows, settings=None: [],
        "should_queue_tabular_generated_output_background": lambda row_count, batch_count, settings: False,
        "upload_generated_analysis_artifact_for_current_user": upload,
        "delete_generated_chat_artifact_for_current_user": lambda *args: None,
        "log_event": lambda *args, **kwargs: None,
    }
    tree = ast.parse(ROUTE_FILE.read_text(encoding="utf-8"), filename=str(ROUTE_FILE))
    nodes = [node for node in tree.body if (isinstance(node, ast.FunctionDef) and node.name in ROUTE_NAMES) or (
        isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "OWED_FILE_NOTE_FORMATS" for target in node.targets)
    )]
    assert len(nodes) == len(ROUTE_NAMES) + 1
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(ROUTE_FILE), "exec"), namespace)
    return namespace, uploads


def _before(message):
    request_intent.bind_request_intent(None)
    request_intent._turn_decisions.clear()
    return get_tabular_generated_output_format(message), exports.get_requested_generated_file_format(message)


def _after(message, files):
    read = request_intent.read_request_intent(lambda **kwargs: _Response(_read_answer(files)), "gpt", message)
    request_intent.bind_request_intent(request_intent.build_request_intent_record(message, read), CONVERSATION_ID)
    route, uploads = _route()
    owed = route["chat_turn_owed_files"](message, CONVERSATION_ID)
    artifacts, tabular = [], []
    route["publish_owed_files"](
        owed, user_message=message, assistant_content=REPLY, conversation_id=CONVERSATION_ID,
        function_results=[], analysis_artifacts=artifacts, tabular_outputs=tabular,
    )
    outcome = route["resolve_owed_file_outcome"](owed, artifacts + tabular)
    return owed, [upload["output_format"] for upload in uploads], outcome, route["note_owed_file_not_made"](REPLY, outcome)


def test_before_the_patterns_told_one_format_and_wrote_another():
    assert_app_version_at_least("1.0.332")
    found = {case: _before(message) for case, (message, _before_formats, _files) in CASES.items()}
    assert found == {case: before for case, (_message, before, _files) in CASES.items()}
    # Two of four requests were told a CSV and would have written another format; one owed nothing.
    assert sum(1 for owed, written in found.values() if owed and written and owed != written) == 2


def test_after_every_owed_file_is_written_in_order():
    assert_app_version_at_least("1.0.332")
    results = {}
    for case, (message, _before_formats, files) in CASES.items():
        owed, written, outcome, content = _after(message, files)
        results[case] = (owed, written)
        assert owed == written == [fmt for fmt, _named in files], case
        assert outcome["owed_file_format"] == owed[0] and outcome["file_created"] is True, case
        assert [entry["format"] for entry in outcome["files"]] == owed, case
        assert all(entry["file_created"] for entry in outcome["files"]), case
        assert content == REPLY, case
    assert results == {
        "NASA-02 t3": (["csv"], ["csv"]),
        "FEMA-02 t3": (["csv"], ["csv"]),
        "TRE-15 t2": (["pdf", "csv"], ["pdf", "csv"]),
        "OIG-10 t3": (["docx", "csv", "pdf"], ["docx", "csv", "pdf"]),
    }
    request_intent.bind_request_intent(None)
    request_intent._turn_decisions.clear()


def test_a_read_that_fails_owes_nothing_and_makes_nothing():
    message = CASES["TRE-15 t2"][0]

    def failing(**kwargs):
        raise RuntimeError("timeout")

    read = request_intent.read_request_intent(failing, "gpt", message)
    request_intent.bind_request_intent(request_intent.build_request_intent_record(message, read), CONVERSATION_ID)
    route, uploads = _route()
    owed = route["chat_turn_owed_files"](message, CONVERSATION_ID)
    artifacts = []
    route["publish_owed_files"](
        owed, user_message=message, assistant_content=REPLY, conversation_id=CONVERSATION_ID,
        function_results=[], analysis_artifacts=artifacts, tabular_outputs=[],
    )
    # No file owed, none written, and no note on the reply (decision C).
    assert owed == [] and uploads == [] and artifacts == []
    assert route["note_owed_file_not_made"](REPLY, route["resolve_owed_file_outcome"](owed, [])) == REPLY
    request_intent.bind_request_intent(None)
    request_intent._turn_decisions.clear()


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
