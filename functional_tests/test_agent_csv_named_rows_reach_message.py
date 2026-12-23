# test_agent_csv_named_rows_reach_message.py
#!/usr/bin/env python3
"""
Functional test for an agent's named CSV rows reaching the saved reply.
Version: 1.0.332
Implemented in: 1.0.130; request-intent record from 1.0.332

In run 20 (NASA-02 turn 3) a person asked an agent to "put the exceptions in a CSV". The agent
filtered one 1 x 5 row and named it with GeneratedFile.use_action_result, and the server attached
that CSV to the saved reply. The reply then ended with a note that the app "did not start
background processing of the full dataset" and covered "only what fits in a single chat response".
The keyword detectors had nominated a background export, and the request check had withheld it,
so the note was added although the turn had attached the complete file itself.

This test ensures that:
- a streamed agent turn that owes a CSV and names a 1 x 5 action result ends with that CSV
  attached to the saved reply, counted as made, with no withheld-background note;
- when publishing the CSV fails, nothing counts as made and the reply says no file was made;
- the owed-file outcome counts only files attached to the reply: a payload or a selection
  without an artifact never counts, and a queued run is pending, not made;
- from 1.0.332 the file owed is the turn's request-intent record's, not the keyword
  nomination's, and no reply carries a note about a background run held back.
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

from test_support.chat_sources import CHAT_SOURCES
from test_support.versioning import assert_app_version_at_least  # noqa: E402

from agent_interaction_contracts import REPLY_NO_FILE_NOTE  # noqa: E402
import functions_generated_file_exports as exports  # noqa: E402
import functions_request_intent as request_intent  # noqa: E402
from functions_assistant_table_exports import has_generated_tabular_csv_output  # noqa: E402

IMPLEMENTED_VERSION = "1.0.130"
CHAT_ROUTE_FILE = CHAT_SOURCES

REQUEST = "Put the exceptions in a CSV so the engineer can review them."
CONVERSATION_ID = "conversation-nasa-02"
COLUMNS = ["contact_id", "start_utc", "stop_exclusive_utc", "station_alias", "evidence_kind"]
EXCEPTION_ROW = {
    "contact_id": "EX-CONTACT-01",
    "start_utc": "2026-11-15T23:10:00Z",
    "stop_exclusive_utc": "2026-11-15T23:25:00Z",
    "station_alias": "EX-Ground-X",
    "evidence_kind": "register only; not in the archive",
}
REPLY = (
    "I generated the exception CSV with the one contact present in the register but absent "
    "from the archive:\n\n| " + " | ".join(COLUMNS) + " |\n|" + "---|" * len(COLUMNS) + "\n| "
    + " | ".join(EXCEPTION_ROW[column] for column in COLUMNS) + " |"
)
# The turn's action results as the agent's citations hold them: the filter, then the name.
AGENT_CITATIONS = [
    {
        "plugin_name": "TabularProcessingPlugin",
        "function_name": "filter_rows",
        "success": True,
        "function_result": json.dumps({"row_count": 1, "rows": [EXCEPTION_ROW]}),
    },
    {
        "plugin_name": exports.NAMED_ACTION_RESULT_PLUGIN_NAME,
        "function_name": exports.NAMED_ACTION_RESULT_FUNCTION_NAME,
        "success": True,
        "function_result": json.dumps({
            "selected": True, "row_count": 1, "columns": COLUMNS, "rows_truncated": False,
            "results": [{"function_name": "filter_rows", "plugin_name": "TabularProcessingPlugin"}],
        }),
    },
]
ROUTE_NAMES = {
    "maybe_create_generated_file_output", "resolve_owed_file_outcome", "note_owed_file_not_made",
    "_generated_output_failed", "_generated_output_attached", "_generated_output_pending",
    "complete_attached_file_formats", "publish_owed_files", "owed_files_not_made",
}


class _Response:
    def __init__(self, text):
        self.choices = [type("Choice", (), {"message": type("Message", (), {"content": text})()})()]


def _decide(user_message=REQUEST):
    """The turn's request-intent record (from 1.0.332): one CSV owed, no background run."""
    answer = {
        "file_request": {
            "files": [{"format": "csv", "format_named": True}],
            "continues_previous_file_request": False, "forbids_files": False,
        },
        "background_run": {"full_export": False, "full_analysis": False, "per_row_output": False, "forbidden": False},
    }
    read = request_intent.read_request_intent(lambda **kwargs: _Response(json.dumps(answer)), "gpt", user_message)
    decision = request_intent.build_request_intent_record(user_message, read)
    request_intent.bind_request_intent(decision, conversation_id=CONVERSATION_ID)
    return decision


def _route(upload=None):
    """The route's publication and reply-outcome functions, run against the real export code."""
    uploads, logged = [], []

    def default_upload(**kwargs):
        uploads.append(kwargs)
        return {"message": {"id": f"{kwargs['conversation_id']}_generated_file_1", "file_name": kwargs["file_name"]}}

    namespace = {
        "logging": logging,
        "REPLY_NO_FILE_NOTE": REPLY_NO_FILE_NOTE,
        "ACTION_FILE_EXPORT": request_intent.ACTION_FILE_EXPORT,
        "action_withheld": request_intent.action_withheld,
        "current_request_intent": request_intent.current_request_intent,
        "maybe_create_assistant_file_generated_output": lambda **kwargs: None,
        "RequestIntentWithheldError": request_intent.RequestIntentWithheldError,
        "MixedSourceCancellationError": type("MixedSourceCancellationError", (Exception,), {}),
        "raise_if_mixed_source_cancelled": lambda *args, **kwargs: None,
        "get_current_user_id": lambda: "owner",
        "_has_generated_tabular_csv_output": has_generated_tabular_csv_output,
        "has_generated_file_output": exports.has_generated_file_output,
        "build_generated_file_export": exports.build_generated_file_export,
        "build_generated_file_artifact_metadata": exports.build_generated_file_artifact_metadata,
        "_safe_int": lambda value, default=0: int(value) if str(value or "").isdigit() else default,
        "get_settings": lambda: {},
        "_build_tabular_generated_output_row_batches": lambda rows, settings=None: [],
        "should_queue_tabular_generated_output_background": lambda row_count, batch_count, settings: False,
        "upload_generated_analysis_artifact_for_current_user": upload or default_upload,
        "delete_generated_chat_artifact_for_current_user": lambda *args: None,
        "log_event": lambda message, extra=None, **kwargs: logged.append((message, extra)),
    }
    tree = ast.parse(CHAT_ROUTE_FILE.read_text(encoding="utf-8"), filename=str(CHAT_ROUTE_FILE))
    nodes = [node for node in tree.body if (isinstance(node, ast.FunctionDef) and node.name in ROUTE_NAMES) or (
        isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "OWED_FILE_NOTE_FORMATS" for target in node.targets)
    )]
    assert len(nodes) == len(ROUTE_NAMES) + 1
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(CHAT_ROUTE_FILE), "exec"), namespace)
    return namespace, uploads, logged


def _finish_streamed_turn(route, reply=REPLY):
    """The streaming route's order from publication to the saved reply's text and outcome."""
    analysis_artifacts, tabular_outputs = [], []
    owed = request_intent.owed_files(request_intent.current_request_intent(REQUEST, CONVERSATION_ID))
    route["publish_owed_files"](
        owed, user_message=REQUEST, assistant_content=reply, conversation_id=CONVERSATION_ID,
        function_results=AGENT_CITATIONS, analysis_artifacts=analysis_artifacts, tabular_outputs=tabular_outputs,
    )
    outcome = route["resolve_owed_file_outcome"](owed, analysis_artifacts + tabular_outputs)
    return route["note_owed_file_not_made"](reply, outcome), outcome, analysis_artifacts


def test_streamed_agent_turn_ends_with_the_named_csv_on_the_message():
    """NASA-02 turn 3: the 1 x 5 named result is the attached CSV, and the reply claims nothing else."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    decision = _decide()
    assert decision["permissions"] == {"file_export": "allowed", "background_run": "withheld"}
    assert decision["background_kinds"] == [] and request_intent.owed_files(decision) == ["csv"]
    route, uploads, _logged = _route()
    content, outcome, artifacts = _finish_streamed_turn(route)
    assert len(uploads) == 1 and uploads[0]["output_format"] == "csv"
    assert uploads[0]["file_content"].splitlines() == [",".join(COLUMNS), ",".join(EXCEPTION_ROW[c] for c in COLUMNS)]
    assert artifacts[0]["artifact_message_id"] == f"{CONVERSATION_ID}_generated_file_1"
    assert artifacts[0]["row_count"] == 1 and artifacts[0]["preview_columns"] == COLUMNS
    assert artifacts[0]["row_source"] == exports.ROW_SOURCE_CURRENT_ACTION
    assert outcome == {
        "owed_file_format": "csv", "file_created": True, "file_pending": False, "file_failure_reported": False,
        "files": [{"format": "csv", "file_created": True, "file_pending": False, "file_failure_reported": False}],
    }
    # The file is attached and complete: no note that background processing was held back.
    assert content == REPLY


def test_a_csv_that_fails_to_publish_is_not_made_and_the_reply_says_so():
    _decide()

    def failing_upload(**kwargs):
        raise RuntimeError("storage unavailable")

    route, _uploads, logged = _route(upload=failing_upload)
    content, outcome, artifacts = _finish_streamed_turn(route)
    assert artifacts == [] and outcome["file_created"] is False and outcome["file_pending"] is False
    assert content.endswith(REPLY_NO_FILE_NOTE.format(output_format="CSV"))
    # No background run was asked for, so none is reported as held back (from 1.0.332).
    assert "did not start background processing" not in content
    assert any("Failed to save generated file artifact" in message for message, _extra in logged)


def test_only_a_file_on_the_message_counts_as_made():
    _decide()
    route, _uploads, _logged = _route()
    resolve = route["resolve_owed_file_outcome"]
    payload_only = {"output_format": "csv", "file_name": "exceptions.csv", "row_count": 1}
    assert resolve(["csv"], [payload_only])["file_created"] is False
    queued = {"output_format": "csv", "file_name": "exceptions.csv", "export_run_id": "run-1"}
    pending = resolve(["csv"], [queued])
    assert pending["file_created"] is False and pending["file_pending"] is True
    assert route["note_owed_file_not_made"]("Started.", pending) == "Started."
    workspace = {"output_format": "csv", "document_id": "doc-1"}
    assert resolve(["csv"], [workspace])["file_created"] is True
    failed = {"output_format": "csv", "artifact_message_id": "m-1", "status": "failed"}
    failed_outcome = resolve(["csv"], [failed])
    assert failed_outcome["file_created"] is False and failed_outcome["file_failure_reported"] is True


def test_several_owed_files_are_each_counted_and_noted():
    """From 1.0.332 a turn may owe several files; each one not made gets its own note."""
    route, _uploads, _logged = _route()
    made = {"output_format": "pdf", "artifact_message_id": "m-1"}
    outcome = route["resolve_owed_file_outcome"](["pdf", "csv", "pdf"], [made])
    assert [entry["format"] for entry in outcome["files"]] == ["pdf", "csv"]
    assert outcome["owed_file_format"] == "pdf" and outcome["file_created"] is False
    assert route["owed_files_not_made"](outcome) == ["csv"]
    noted = route["note_owed_file_not_made"]("Done.", outcome)
    assert noted == "Done.\n\n" + REPLY_NO_FILE_NOTE.format(output_format="CSV")
    formats = route["complete_attached_file_formats"]
    complete = {"output_format": "csv", "artifact_message_id": "m-1"}
    assert formats([complete]) == ["csv"]
    assert formats([{**complete, "rows_truncated": True}]) == []


def test_no_route_adds_a_held_back_note():
    source = CHAT_ROUTE_FILE.read_text(encoding="utf-8")
    assert "append_request_intent_withheld_notice" not in source
    assert source.count("publish_owed_files(") == 4


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
