#!/usr/bin/env python3
# test_agent_table_answer_kept.py
"""
Functional test for agent mode keeping its answer when a request covers a whole table.
Version: 1.0.371
Implemented in: 1.0.371

This test ensures that an analysis of a table within the inline limits is answered in the turn
and starts no background run, that the status of a run that does start follows the reply instead
of replacing it, and that a source left to a background run is saved as pending, so the next turn
reads it again.

The cases come from saved run 27 conversations: the request-intent record and row counts of the
three background runs of NASA-02 turn 1 and NASA-03 turn 2, and the history check's answer on
NASA-03 turn 3. Names, ids and wording are replaced.
"""

import ast
import asyncio
import json
import logging
import sys
from pathlib import Path
from types import ModuleType

import pytest

TESTS_DIR = Path(__file__).resolve().parent
APP_DIR = TESTS_DIR.parent / "application" / "single_app"
sys.path[:0] = [str(APP_DIR), str(TESTS_DIR)]

import functions_mixed_source_orchestration as mixed_source  # noqa: E402
import functions_request_intent as request_intent  # noqa: E402
from functions_tabular_orchestration import (  # noqa: E402
    get_tabular_generated_output_task_type,
    question_requests_tabular_exhaustive_row_output,
    question_requests_tabular_generated_output,
    question_requests_tabular_hierarchical_analysis,
)
from functions_generated_file_exports import has_generated_file_output  # noqa: E402
from test_mixed_source_chat_search_consistency import _load_shared_tabular_executor, _source  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_tabular_row_orchestration_scale import (  # noqa: E402
    CHAT_ROUTE,
    _load_direct_source_queue_helpers,
    _load_generated_output_router,
)

EXPORTS_FILE = APP_DIR / "functions_tabular_generated_exports.py"
CHAT_ROUTE_FILE = APP_DIR / "route_backend_chats.py"
CONVERSATION_ID = "conversation-1"
SETTINGS = {"enable_tabular_hierarchical_analysis": True}
# The saved runs: (turn, rows in the table the run was queued for).
SAVED_RUNS = [("NASA-02 turn 1", 3), ("NASA-03 turn 2", 4), ("NASA-03 turn 2", 8)]
QUESTION = "Compare the heater plan with the readings and tell me which steps are at risk."
ANSWER = "Two steps are at risk: the second heater step overlaps the payload window."


@pytest.fixture(autouse=True)
def _open_evidence(monkeypatch):
    # The content-screening gate reads Cosmos; it has its own tests.
    monkeypatch.setattr(mixed_source, "assert_evidence_available", lambda evidence, user_id=None, **kwargs: None)


def _lift(source, names, namespace=None, constants=()):
    """Compile named top-level parts of a module that cannot be imported without Azure."""
    tree = ast.parse(source.read_text(encoding="utf-8"))
    nodes = [
        node for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name in names)
        or (isinstance(node, ast.Assign) and any(getattr(target, "id", "") in constants for target in node.targets))
    ]
    assert len(nodes) == len(names) + len(constants)
    namespace = {} if namespace is None else namespace
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "lifted", "exec"), namespace)
    return namespace


EXPORT_RULES = _lift(
    EXPORTS_FILE,
    {
        "should_queue_tabular_generated_output_background", "_resolve_tabular_source_batch_capacity",
        "_safe_int", "_settings_int", "_settings_bool",
    },
    constants={"TABULAR_EXPORT_DEFAULT_INLINE_MAX_ROWS", "TABULAR_EXPORT_DEFAULT_INLINE_MAX_BATCHES"},
)
STATUS_TEXT = _lift(
    CHAT_ROUTE,
    {
        "note_tabular_background_work", "_build_active_tabular_background_handoff_content",
        "_build_tabular_background_handoff_content", "_build_tabular_generated_output_system_message",
        "_is_active_tabular_background_handoff", "_tabular_background_handoff_has_preview",
        "_format_tabular_background_handoff_row_phrase", "_safe_int",
        "_generated_output_failed", "_generated_output_attached", "_generated_output_pending",
    },
    {
        "TABULAR_RUN_TASK_COMBINED": "combined",
        "TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS": "hierarchical_analysis",
        "has_generated_file_output": has_generated_file_output,
    },
)
CONTINUITY = _lift(
    CHAT_ROUTE_FILE,
    {
        "_build_mixed_source_continuity_refs", "_build_continuity_read_facts", "_continuity_count",
        "_build_reauthorized_continuity_decision", "_can_reuse_prior_grounded_history",
    },
    {
        "EVIDENCE_ENVELOPE_BOUNDS_FIELD": mixed_source.EVIDENCE_ENVELOPE_BOUNDS_FIELD,
        "EVIDENCE_ENVELOPE_BOUND_COUNT_KEYS": mixed_source.EVIDENCE_ENVELOPE_BOUND_COUNT_KEYS,
    },
)


def _bind_saved_intent(question=QUESTION, *, files=(), per_row=False, full_export=False):
    """The saved record: a full analysis, no file, decided by the model's read."""
    record = request_intent.build_request_intent_record(question, {
        "file_request": {"files": [{"format": name, "format_named": True} for name in files]},
        "background_run": {"full_analysis": True, "per_row_output": per_row, "full_export": full_export},
    })
    if not files:
        assert record["background_kinds"] == ["full_analysis"]
        assert record["sources"]["background_run"] == "model"
    request_intent.bind_request_intent(record, conversation_id=CONVERSATION_ID)


def _run_metadata(run):
    return {
        "background_export": True, "export_run_id": run["id"], "status": "queued",
        "task_type": run["task_type"], "output_format": run["output_format"], "row_count": run["row_count"],
    }


def _intent_dependencies(queued):
    return {
        "_safe_int": EXPORT_RULES["_safe_int"],
        "should_queue_tabular_generated_output_background": (
            EXPORT_RULES["should_queue_tabular_generated_output_background"]
        ),
        "question_requests_tabular_generated_output": question_requests_tabular_generated_output,
        "question_requests_tabular_hierarchical_analysis": question_requests_tabular_hierarchical_analysis,
        "raise_if_mixed_source_cancelled": lambda *args, **kwargs: None,
        "queue_tabular_generated_output_run": lambda **kwargs: queued.append(kwargs) or {
            "id": f"run-{len(queued)}", "task_type": kwargs.get("task_type"),
            "output_format": kwargs.get("output_format"),
            "row_count": kwargs["source_descriptor"]["expected_row_count"], "batch_count": 1,
        },
        "build_background_tabular_generated_output_metadata": _run_metadata,
        "build_tabular_post_processing_activity_payload": lambda *args, **kwargs: {},
        "logging": logging,
        "log_event": lambda *args, **kwargs: None,
    }


def _queue_direct(monkeypatch, row_count, settings=None, action_mode=None, row_text="value"):
    """Run the direct preflight over a CSV with ``row_count`` rows; returns (output, queued)."""
    queued = []

    class QueryResult(str):
        internal_metadata = {
            "tabular_generated_export_source": {"kind": "query_tabular_data"},
            "tabular_source_authorization": {"source": "workspace"},
        }

    class Plugin:
        def _resolve_blob_location_with_fallback(self, *args, **kwargs):
            return "user-documents", "user-1/heater-plan.csv"

        def _query_csv_data_in_bounded_chunks(self, *args, **kwargs):
            return QueryResult(json.dumps({"total_matches": row_count, "data": [{"step": row_text}]}))

    module = ModuleType("semantic_kernel_plugins.tabular_processing_plugin")
    module.TabularProcessingPlugin = Plugin
    monkeypatch.setitem(sys.modules, "semantic_kernel_plugins.tabular_processing_plugin", module)
    helpers = _load_direct_source_queue_helpers({
        **_intent_dependencies(queued),
        "_resolve_tabular_source_batch_capacity": EXPORT_RULES["_resolve_tabular_source_batch_capacity"],
        "question_requests_tabular_exhaustive_row_output": question_requests_tabular_exhaustive_row_output,
        "_get_tabular_generated_output_batch_budget": lambda settings=None: {"max_rows": 50, "max_chars": 60000},
        "_get_tabular_generated_output_task_type": get_tabular_generated_output_task_type,
        "get_tabular_generated_output_format": lambda question: next(iter(
            request_intent.owed_files(request_intent._current_decision.get())), None),
        "dedupe_tabular_file_contexts": lambda contexts=None: list(contexts or []),
        "_build_failed_tabular_generated_output_metadata": lambda *args: {"status": "failed"},
    })
    output = helpers["maybe_queue_direct_tabular_generated_output"](
        user_question=QUESTION, file_contexts=[{"file_name": "heater-plan.csv", "source_hint": "workspace"}],
        user_id="user-1", conversation_id=CONVERSATION_ID, gpt_model="model",
        settings={**SETTINGS, **(settings or {})},
        planner_metadata={"action_mode": action_mode} if action_mode else None,
    )
    return output, queued


@pytest.mark.parametrize("case,row_count", SAVED_RUNS)
def test_the_saved_turns_start_no_background_run(monkeypatch, case, row_count):
    _bind_saved_intent()
    # What queued the run before: the request's kind alone, with no row count.
    assert get_tabular_generated_output_task_type(False, True, SETTINGS) == "hierarchical_analysis"
    output, queued = _queue_direct(monkeypatch, row_count)
    assert output is None and queued == [], case


def test_the_job_systems_own_limits_decide(monkeypatch):
    _bind_saved_intent()
    assert _queue_direct(monkeypatch, 500)[1] == []
    output, queued = _queue_direct(monkeypatch, 501)
    assert len(queued) == 1 and output["row_count"] == 501
    # The administrator's limit is the one used.
    assert len(_queue_direct(monkeypatch, 8, {"tabular_generated_output_inline_max_rows": 5})[1]) == 1
    # Wide rows pass the batch limit before the row limit: 400 rows of 20,000 characters.
    assert _queue_direct(monkeypatch, 400)[1] == []
    assert len(_queue_direct(monkeypatch, 400, row_text="x" * 20000)[1]) == 1


def test_requested_files_and_analyze_actions_are_not_decided_here(monkeypatch):
    # A file for every row is the run's product, not the reply: it still queues at any size.
    _bind_saved_intent(files=("csv",), full_export=True)
    output, queued = _queue_direct(monkeypatch, 4)
    assert len(queued) == 1 and output["task_type"] == "combined"
    _bind_saved_intent(per_row=True, files=("md",))
    assert len(_queue_direct(monkeypatch, 4)[1]) == 1
    # An Analyze document action follows its run to the end.
    _bind_saved_intent()
    assert len(_queue_direct(monkeypatch, 4, action_mode="analyze")[1]) == 1


@pytest.mark.parametrize("total_matches,runs", [(8, 0), (3000, 1)])
def test_the_step_after_the_read_follows_the_same_limits(total_matches, runs):
    _bind_saved_intent()
    queued = []

    async def no_thought(*args, **kwargs):
        return None

    router = _load_generated_output_router({
        **_intent_dependencies(queued),
        "MixedSourceCancellationError": mixed_source.MixedSourceCancellationError,
        "get_tabular_generated_output_format": lambda question: None,
        "question_requests_tabular_structured_object_output": lambda question: False,
        "_build_tabular_generated_output_candidate_diagnostics": lambda values: [],
        "_build_tabular_generated_output_source_candidate": lambda values: {
            "filename": "heater-plan.csv", "total_matches": total_matches, "rows": [{"step": 1}],
            # A read that returned part of the table queued a run whatever the table's size.
            "full_result_available": False, "page_count": 1,
        },
        "_build_tabular_generated_output_source_authorization": lambda source: {},
        "_build_tabular_generated_output_query_descriptor": lambda *args: {
            "batch_max_rows": 50, "expected_row_count": total_matches,
        },
        "emit_tabular_post_processing_thought": no_thought,
    })
    output = asyncio.run(router(
        user_question=QUESTION, invocations=[object()], gpt_model="model", settings=SETTINGS,
        conversation_id=CONVERSATION_ID, user_id="user-1",
    ))
    assert len(queued) == runs and bool(output) is bool(runs)


def _queued_analysis(row_count, source_file_name, run_id="run-1"):
    return {
        "background_export": True, "export_run_id": run_id, "status": "queued", "output_format": "md",
        "task_type": "hierarchical_analysis", "row_count": row_count, "source_file_name": source_file_name,
    }


def test_the_reply_is_kept_and_the_status_follows_it():
    note = STATUS_TEXT["note_tabular_background_work"]
    queued = _queued_analysis(3000, "readings.csv")
    status = STATUS_TEXT["_build_tabular_background_handoff_content"](queued)
    assert note(ANSWER, [queued]) == f"{ANSWER}\n\n{status}"
    assert note(note(ANSWER, [queued]), [queued]).count(status) == 1
    # No words: the status is the reply, as before.
    assert note("  ", [queued]) == status
    # No run, or a finished one: the reply as it was.
    assert note(ANSWER, []) == ANSWER
    assert note(ANSWER, [{**queued, "status": "completed"}]) == ANSWER


def test_every_run_is_named():
    note = STATUS_TEXT["note_tabular_background_work"]
    reply = note(ANSWER, [_queued_analysis(3000, "readings.csv"), _queued_analysis(900, "plan.csv", "run-2")])
    answer, readings, plan = reply.split("\n\n")
    assert answer == ANSWER
    assert readings.startswith("readings.csv: ") and "3,000 rows" in readings
    assert plan.startswith("plan.csv: ") and "900 rows" in plan


def test_file_content_the_run_makes_instead_is_not_shown():
    note = STATUS_TEXT["note_tabular_background_work"]
    queued = {**_queued_analysis(3000, "readings.csv"), "task_type": "structured_export", "output_format": "json"}
    status = STATUS_TEXT["_build_tabular_background_handoff_content"](queued)
    assert note('[{"step": 1}]', [queued], ["json"]) == status
    # A CSV the run makes leaves an ordinary reply.
    csv_run = {**queued, "output_format": "csv"}
    assert note(ANSWER, [csv_run], ["csv"]).startswith(ANSWER)


def test_the_reply_model_is_told_the_application_adds_the_status():
    queued = _queued_analysis(3000, "readings.csv")
    message = STATUS_TEXT["_build_tabular_generated_output_system_message"](queued)
    assert STATUS_TEXT["_build_tabular_background_handoff_content"](queued) in message
    assert "Use this exact" not in message and "adds the status below" in message


def test_every_reply_path_keeps_the_reply():
    source = CHAT_ROUTE_FILE.read_text(encoding="utf-8")
    # The two chat routes and the resumed turn, and the definition.
    assert source.count("note_tabular_background_work(") == 4
    # One definition and the one caller inside it: no path sets the reply to the status itself.
    assert source.count("_build_active_tabular_background_handoff_content(") == 2


def test_the_follow_through_pass_reads_the_agents_answer():
    """It reads the reply as it was before the status is added, so it judges the reply and not the
    job's status. From 1.0.421 it runs once the reply's files are made, on a copy taken before."""
    source = CHAT_ROUTE_FILE.read_text(encoding="utf-8")
    copies, statuses, passes, handoffs, pass_lines, checks, saves = {}, {}, [], {}, [], [], []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) and any(
            isinstance(target, ast.Name) and target.id == "answer_text" for target in node.targets
        ):
            copies[node.value.id] = node.lineno
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and (
            getattr(node.value.func, "id", "") == "_build_assistant_file_output_handoff"
        ):
            handoffs[node.targets[0].id] = node.lineno
        elif isinstance(node, ast.Assign) and any(
            getattr(target, "id", "") == "fresh_finalization_manifest" for target in node.targets
        ):
            checks.append(node.lineno)
        elif isinstance(node, ast.Assign) and any(
            getattr(target, "id", "") == "agent_runtime_metadata" for target in node.targets
        ):
            saves.append(node.lineno)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "note_tabular_background_work":
            statuses.update({name.id: node.lineno for name in node.args[:1] if isinstance(name, ast.Name)})
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "run_chat_turn_follow_through":
            passes.append({item.arg: item.value for item in node.keywords}["answer"].id)
            pass_lines.append(node.lineno)
    assert set(copies) == {"ai_message", "accumulated_content"}
    assert all(copies[reply] < statuses[reply] for reply in copies)
    assert passes == ["answer_text", "answer_text"]
    # A JSON or XML file takes the place of the reply's text, so the copy comes before that too.
    assert all(copies[reply] < handoffs[reply] for reply in copies)
    # In the stream the pass, which waits for a model, comes before the last check of the reply's
    # sources: nothing slow may come between that check and the save.
    stream_pass, last_check = max(pass_lines), max(checks)
    assert copies["accumulated_content"] < stream_pass < last_check < max(saves)


def _read_table(direct_output=None):
    execute, runner_calls = _load_shared_tabular_executor()
    execute.__globals__.update({
        "maybe_queue_search_tabular_generated_output": lambda **kwargs: direct_output,
        "EVIDENCE_STATUS_PENDING": mixed_source.EVIDENCE_STATUS_PENDING,
        "EVIDENCE_STATUS_FAILED": mixed_source.EVIDENCE_STATUS_FAILED,
    })
    manifest = [{**_source("plan", "plan.csv", "tabular"), "authorization_status": "authorized", "source_version": 1}]
    result = execute(
        tabular_sources=manifest, selection_mode="selected", has_narrative_sources=False,
        user_question="Count the rows in the table.", user_id="user-1", conversation_id=CONVERSATION_ID,
        gpt_model="model", settings={},
    )
    return manifest, result["evidence_envelopes"], runner_calls


def _next_turn(manifest, envelopes):
    refs = CONTINUITY["_build_mixed_source_continuity_refs"](manifest, envelopes, "selected")
    decision = CONTINUITY["_build_reauthorized_continuity_decision"](refs, manifest, explicit_selection=False)
    # The history check's saved answer on NASA-03 turn 3: history is enough.
    reused = CONTINUITY["_can_reuse_prior_grounded_history"]({"can_answer_from_history": True}, decision)
    return refs, decision, reused


def test_a_source_left_to_a_run_is_read_again_on_the_next_turn():
    manifest, envelopes, runner_calls = _read_table(_queued_analysis(3000, "plan.csv"))
    assert runner_calls == []
    assert envelopes[0]["status"] == "pending" and envelopes[0]["coverage"]["terminal"] is False
    ledger = mixed_source.build_terminal_coverage_ledger(manifest, envelopes)
    assert ledger["pending_source_count"] == 1 and ledger["completed_source_count"] == 0
    assert ledger["entries"][0]["reason"] == "pending_durable_evidence"
    refs, decision, reused = _next_turn(manifest, envelopes)
    assert refs[0]["status"] == "pending" and decision["incomplete_prior_source_count"] == 1
    assert decision["requires_native_execution"] is True and reused is False
    # As saved before the fix, the same turn was a completed read and nothing was read again.
    before = [{**envelopes[0], "status": "completed"}]
    assert _next_turn(manifest, before)[2] is True


def test_a_run_that_could_not_start_is_a_failed_read():
    manifest, envelopes, _calls = _read_table({**_queued_analysis(0, "plan.csv"), "status": "failed"})
    assert envelopes[0]["status"] == "failed" and "could not be started" in envelopes[0]["summary"]
    assert _next_turn(manifest, envelopes)[2] is False


def test_a_table_read_in_the_turn_is_still_completed():
    manifest, envelopes, runner_calls = _read_table()
    assert len(runner_calls) == 1
    assert envelopes[0]["status"] == "completed" and envelopes[0]["coverage"]["terminal"] is True
    assert _next_turn(manifest, envelopes)[2] is True


def test_version():
    assert_app_version_at_least("1.0.371")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
