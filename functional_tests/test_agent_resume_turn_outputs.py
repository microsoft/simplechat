#!/usr/bin/env python3
# test_agent_resume_turn_outputs.py
"""
Functional test for a resumed agent turn that counts the files its own steps made.
Version: 1.0.332
Implemented in: 1.0.194

This test ensures that the reply written after the person answers an agent's question counts
the files the turn's own steps made or queued before the question (the continuation keeps them
as `turn_outputs`): a completed export is the file the reply names, a running one is the
background hand-off, and the no-file note is written only when the turn has no file. The
saved data of run 23 (NASA-02 turn 3: a 3-row CSV export queued before the question, an empty
agent reply after the answer) is the case it is proven on.
"""

import ast
from copy import deepcopy
from pathlib import Path
import sys

import pytest

from test_support.chat_sources import CHAT_SOURCES

ROOT = Path(__file__).resolve().parents[1]
SINGLE_APP_DIR = ROOT / "application" / "single_app"
CHAT_ROUTE_FILE = CHAT_SOURCES
sys.path.insert(0, str(SINGLE_APP_DIR))

from agent_interaction_contracts import (  # noqa: E402
    AGENT_EMPTY_REPLY_NO_FILE_NOTE, AGENT_EMPTY_REPLY_NOTE, REPLY_NO_FILE_NOTE,
)
from functions_generated_file_exports import has_generated_file_output  # noqa: E402
import functions_request_intent as request_intent  # noqa: E402

REQUEST = "Put the three exceptions in a CSV."
CONVERSATION_ID = "conversation-1"

# The queued export the turn's own tabular step recorded before the agent asked its question,
# in the shape build_background_tabular_generated_output_metadata gives it (ids replaced).
QUEUED_EXPORT = {
    "run_id": "export-run-1", "export_run_id": "export-run-1", "status": "queued",
    "output_format": "csv", "row_count": 3, "background_export": True, "capability": "tabular",
    "handoff_mode": "background_export", "task_type": "structured_export",
    "summary": "Queued structured CSV export for 3 row(s).",
}
# The same run as its status read answers once it completed and published its file.
COMPLETED_EXPORT = {
    "run_id": "export-run-1", "status": "completed", "output_format": "csv", "row_count": 3,
    "background_export": False, "artifact_message_id": "conversation-1_generated_file_1",
    "file_name": "exceptions.csv",
}


def _finalizer(run_status):
    """The real finalizer and its helpers, with storage and file publication replaced."""
    reads = []
    namespace = {
        "deepcopy": deepcopy,
        "AGENT_EMPTY_REPLY_NOTE": AGENT_EMPTY_REPLY_NOTE,
        "AGENT_EMPTY_REPLY_NO_FILE_NOTE": AGENT_EMPTY_REPLY_NO_FILE_NOTE,
        "REPLY_NO_FILE_NOTE": REPLY_NO_FILE_NOTE,
        "ACTION_FILE_EXPORT": "file_export",
        "TABULAR_RUN_TASK_COMBINED": "combined",
        "TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS": "hierarchical_analysis",
        "action_withheld": lambda message, action, conversation_id=None: False,
        "has_generated_file_output": has_generated_file_output,
        "XsdGeneratedOutputValidationError": type("XsdGeneratedOutputValidationError", (ValueError,), {}),
        "restore_request_intent": request_intent.restore_request_intent,
        "bind_request_intent": lambda record, conversation_id=None: record,
        "owed_files": request_intent.owed_files,
        # An empty reply and citations without rows make no file of their own, as in run 23.
        "maybe_create_generated_file_output": lambda **kwargs: None,
        "maybe_create_assistant_file_generated_output": lambda **kwargs: None,
        "get_tabular_generated_output_run_status": (
            lambda user_id, run_id: reads.append((user_id, run_id)) or deepcopy(run_status)
        ),
        "_build_generated_analysis_metadata": lambda generated_analysis_artifacts, generated_tabular_outputs: {
            "generated_analysis_artifacts": list(generated_analysis_artifacts),
            "generated_tabular_outputs": list(generated_tabular_outputs),
        },
    }
    tree = ast.parse(CHAT_ROUTE_FILE.read_text(encoding="utf-8"), filename=str(CHAT_ROUTE_FILE))
    names = {
        "finalize_resumed_agent_reply", "_current_turn_outputs", "_build_assistant_file_output_handoff",
        "resolve_owed_file_outcome", "note_owed_file_not_made", "publish_owed_files", "owed_files_not_made",
        "_generated_output_failed", "_generated_output_attached", "_generated_output_pending",
        "note_tabular_background_work", "_build_active_tabular_background_handoff_content", "_build_tabular_background_handoff_content",
        "_is_active_tabular_background_handoff", "_tabular_background_handoff_has_preview",
        "_format_tabular_background_handoff_row_phrase", "_safe_int",
    }
    nodes = [node for node in tree.body if (isinstance(node, ast.FunctionDef) and node.name in names) or (
        isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "OWED_FILE_NOTE_FORMATS" for target in node.targets)
    )]
    assert len(nodes) == len(names) + 1
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(CHAT_ROUTE_FILE), "exec"), namespace)
    return namespace["finalize_resumed_agent_reply"], reads


def _finish(run_status, turn_outputs):
    finalize, reads = _finalizer(run_status)
    finished = finalize(
        user_message=REQUEST, reply="", conversation_id=CONVERSATION_ID, user_id="owner",
        agent_citations=[{"function_name": "search"}] * 4, turn_outputs=turn_outputs,
        # The turn's request-intent record as the question kept it (from 1.0.332).
        request_intent={
            "contract_version": request_intent.REQUEST_INTENT_CONTRACT_VERSION, "status": "answered",
            "files": [{"format": "csv", "format_named": True}],
        },
    )
    return finished, reads


def test_before_the_fix_the_turn_lost_its_queued_export():
    print("Testing the run 23 case without the turn's outputs...")
    finished, reads = _finish(COMPLETED_EXPORT, None)
    # What run 23 saved: no file counted, and a note saying none was made.
    assert finished["content"] == AGENT_EMPTY_REPLY_NO_FILE_NOTE.format(output_format="CSV")
    assert finished["metadata"]["agent_reply_outcome"]["file_created"] is False
    assert reads == []
    print("Test passed!")


def test_a_completed_export_is_the_file_the_reply_names():
    print("Testing a resumed turn whose export completed...")
    finished, reads = _finish(COMPLETED_EXPORT, [deepcopy(QUEUED_EXPORT)])
    assert reads == [("owner", "export-run-1")]
    outcome = finished["metadata"]["agent_reply_outcome"]
    assert outcome == {
        "reply_written": False, "owed_file_format": "csv", "file_created": True, "file_pending": False,
        "file_failure_reported": False,
        "files": [{"format": "csv", "file_created": True, "file_pending": False, "file_failure_reported": False}],
    }
    assert '"exceptions.csv"' in finished["content"]
    assert "no CSV file was made" not in finished["content"]
    saved = finished["metadata"]["generated_tabular_outputs"]
    assert len(saved) == 1 and saved[0]["export_run_id"] == "export-run-1" and saved[0]["status"] == "completed"
    print("Test passed!")


def test_a_running_export_is_the_background_handoff():
    print("Testing a resumed turn whose export is still running...")
    running = {**QUEUED_EXPORT, "status": "running"}
    finished, _reads = _finish(running, [deepcopy(QUEUED_EXPORT)])
    outcome = finished["metadata"]["agent_reply_outcome"]
    assert outcome["file_pending"] is True and outcome["file_created"] is False
    assert "background job" in finished["content"] and "3" in finished["content"]
    assert "no CSV file was made" not in finished["content"]
    # A reply the agent wrote is kept, with the run's status after it (from 1.0.371).
    finalize, _reads = _finalizer(running)
    answered = finalize(
        user_message=REQUEST, reply="Two of the readings are outside the limit.", conversation_id=CONVERSATION_ID,
        user_id="owner", agent_citations=[], turn_outputs=[deepcopy(QUEUED_EXPORT)],
    )
    assert answered["content"] == "Two of the readings are outside the limit.\n\n" + finished["content"]
    print("Test passed!")


def test_an_export_whose_run_is_gone_keeps_the_copy_the_question_kept():
    print("Testing a resumed turn whose export run is no longer readable...")
    finished, reads = _finish(None, [deepcopy(QUEUED_EXPORT)])
    assert reads == [("owner", "export-run-1")]
    assert finished["metadata"]["agent_reply_outcome"]["file_pending"] is True
    print("Test passed!")


def test_a_turn_with_no_file_still_says_so():
    print("Testing a resumed turn with no file at all...")
    finished, _reads = _finish(None, [])
    assert finished["content"] == AGENT_EMPTY_REPLY_NO_FILE_NOTE.format(output_format="CSV")
    assert finished["metadata"]["agent_reply_outcome"]["file_created"] is False
    print("Test passed!")


def test_the_question_keeps_the_turns_outputs_and_the_answer_reads_them():
    print("Testing where the turn's outputs are kept and read...")
    runtime = (SINGLE_APP_DIR / "agent_delegation_runtime.py").read_text(encoding="utf-8")
    assert 'descriptor["turn_outputs"] = [' in runtime
    chats = CHAT_ROUTE_FILE.read_text(encoding="utf-8")
    assert chats.count("turn_outputs=generated_analysis_artifacts_list + generated_tabular_outputs_list") == 2
    answer = (SINGLE_APP_DIR / "route_backend_user_input.py").read_text(encoding="utf-8")
    assert 'turn_outputs=descriptor.get("turn_outputs")' in answer
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
