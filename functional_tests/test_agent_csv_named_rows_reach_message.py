# test_agent_csv_named_rows_reach_message.py
#!/usr/bin/env python3
"""
Functional test for an agent's named CSV rows reaching the saved reply.
Version: 1.0.130
Implemented in: 1.0.130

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
- a withheld background run is still reported when the turn did not deliver its file, or when
  it would have delivered an analysis rather than an export.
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
from functions_tabular_orchestration import nominate_side_effect_actions  # noqa: E402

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
            "selected": True, "function_name": "filter_rows", "plugin_name": "TabularProcessingPlugin",
            "row_count": 1, "call_count": 1, "columns": COLUMNS, "rows_truncated": False,
        }),
    },
]
ROUTE_NAMES = {
    "maybe_create_generated_file_output", "resolve_owed_file_outcome", "note_owed_file_not_made",
    "_generated_output_failed", "_generated_output_attached", "_generated_output_pending",
    "complete_attached_file_formats", "append_request_intent_withheld_notice",
}


class _Response:
    def __init__(self, text):
        self.choices = [type("Choice", (), {"message": type("Message", (), {"content": text})()})()]


def _decide(user_message=REQUEST, background="not_wanted"):
    """The request check as it ran: the CSV wanted, the background export withheld."""
    verdict = {"file_export": "wanted", "formats": ["csv"], "background_run": background, "reason": "r"}
    decision = request_intent.resolve_request_intent(
        user_message,
        nominate_actions=nominate_side_effect_actions,
        mode=request_intent.REQUEST_INTENT_MODE_ACTIVE,
        create_completion=lambda **kwargs: _Response(json.dumps(verdict)),
        model="gpt",
    )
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
        "build_request_intent_withheld_notice": request_intent.build_request_intent_withheld_notice,
        "RequestIntentWithheldError": request_intent.RequestIntentWithheldError,
        "MixedSourceCancellationError": type("MixedSourceCancellationError", (Exception,), {}),
        "raise_if_mixed_source_cancelled": lambda *args, **kwargs: None,
        "get_requested_generated_file_format": exports.get_requested_generated_file_format,
        "_resolve_pending_generated_file_format": lambda *args: None,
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
    generated = route["maybe_create_generated_file_output"](
        user_question=REQUEST, assistant_content=reply, conversation_id=CONVERSATION_ID,
        function_results=AGENT_CITATIONS, existing_outputs=[],
    )
    if generated:
        analysis_artifacts.append(generated)
        if generated.get("output_format") == "csv":
            tabular_outputs.append(generated)
    content = route["append_request_intent_withheld_notice"](
        reply, REQUEST, CONVERSATION_ID, generated_outputs=analysis_artifacts + tabular_outputs,
    )
    outcome = route["resolve_owed_file_outcome"]("csv", analysis_artifacts + tabular_outputs, REQUEST, CONVERSATION_ID)
    return route["note_owed_file_not_made"](content, outcome), outcome, analysis_artifacts


def test_streamed_agent_turn_ends_with_the_named_csv_on_the_message():
    """NASA-02 turn 3: the 1 x 5 named result is the attached CSV, and the reply claims nothing else."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    decision = _decide()
    assert decision["permissions"] == {"file_export": "allowed", "background_run": "withheld"}
    assert decision["background_kinds"] == ["full_export"] and decision["nominated_formats"] == ["csv"]
    route, uploads, _logged = _route()
    content, outcome, artifacts = _finish_streamed_turn(route)
    assert len(uploads) == 1 and uploads[0]["output_format"] == "csv"
    assert uploads[0]["file_content"].splitlines() == [",".join(COLUMNS), ",".join(EXCEPTION_ROW[c] for c in COLUMNS)]
    assert artifacts[0]["artifact_message_id"] == f"{CONVERSATION_ID}_generated_file_1"
    assert artifacts[0]["row_count"] == 1 and artifacts[0]["preview_columns"] == COLUMNS
    assert artifacts[0]["row_source"] == exports.ROW_SOURCE_CURRENT_ACTION
    assert outcome == {"owed_file_format": "csv", "file_created": True, "file_pending": False,
                       "file_failure_reported": False, "file_export_withheld": False}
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
    # With no file delivered, the withheld background export is reported as before.
    assert "did not start background processing" in content
    assert any("Failed to save generated file artifact" in message for message, _extra in logged)


def test_only_a_file_on_the_message_counts_as_made():
    _decide()
    route, _uploads, _logged = _route()
    resolve = route["resolve_owed_file_outcome"]
    payload_only = {"output_format": "csv", "file_name": "exceptions.csv", "row_count": 1}
    assert resolve("csv", [payload_only], REQUEST, CONVERSATION_ID)["file_created"] is False
    queued = {"output_format": "csv", "file_name": "exceptions.csv", "export_run_id": "run-1"}
    pending = resolve("csv", [queued], REQUEST, CONVERSATION_ID)
    assert pending["file_created"] is False and pending["file_pending"] is True
    assert route["note_owed_file_not_made"]("Started.", pending) == "Started."
    workspace = {"output_format": "csv", "document_id": "doc-1"}
    assert resolve("csv", [workspace], REQUEST, CONVERSATION_ID)["file_created"] is True
    failed = {"output_format": "csv", "artifact_message_id": "m-1", "status": "failed"}
    failed_outcome = resolve("csv", [failed], REQUEST, CONVERSATION_ID)
    assert failed_outcome["file_created"] is False and failed_outcome["file_failure_reported"] is True


def test_a_withheld_background_run_is_reported_unless_the_turn_delivered_it():
    decision = _decide()
    complete = {"output_format": "csv", "artifact_message_id": "m-1"}
    route, _uploads, _logged = _route()
    formats = route["complete_attached_file_formats"]
    assert formats([complete]) == ["csv"]
    assert formats([{**complete, "rows_truncated": True}]) == []
    assert formats([{"output_format": "csv", "file_name": "x.csv"}]) == []
    notice = request_intent.build_request_intent_withheld_notice
    assert notice(decision, delivered_file_formats=["csv"]) == ""
    assert "did not start background processing" in notice(decision, delivered_file_formats=[])
    assert "did not start background processing" in notice(decision, delivered_file_formats=["json"])
    # A run that would have analyzed every row is not delivered by a file.
    analysis_request = "Review every row of the register and summarize the risks in a CSV."
    analysis = _decide(analysis_request)
    assert "full_analysis" in analysis["background_kinds"]
    assert "did not start background processing" in notice(analysis, delivered_file_formats=["csv"])


def test_both_routes_pass_the_turn_files_to_the_notice():
    source = CHAT_ROUTE_FILE.read_text(encoding="utf-8")
    assert source.count(
        "generated_outputs=generated_analysis_artifacts_list + generated_tabular_outputs_list,"
    ) == 2


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
