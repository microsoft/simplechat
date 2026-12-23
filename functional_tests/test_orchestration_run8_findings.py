#!/usr/bin/env python3
# test_orchestration_run8_findings.py
"""
Functional test for the findings of the fourth test run (build 0.261.510).
Version: 1.0.426
Implemented in: 0.261.514

This test ensures that one pass over a calculation program returns every fault it finds, that
every located fault goes back to the program's author, that the author's calls are bounded by
the turn's budget, that the author is shown what its program produced before the result is
kept, that a turn is not admitted beside an attempt of the turn before it, that a reader of
run history does not fail on a checkpoint an attempt inherited, that two plan rules say what
to change, that a tabular requirement is narrowed to what its step reads, and that the request
resolver's question goes to the planner.
"""

import importlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)
from test_support.orchestration_attempt_modules import attempt_source
from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_merge import TabularMergeLimits, TabularMergeSource, read_tabular_source_records  # noqa: E402
from functions_tabular_relational import (  # noqa: E402
    TabularRelationalError, calculate_relational_sources, normalize_relational_spec,
    relational_program_findings,
)
from functions_tabular_transformations import TabularTransformationEvaluationError  # noqa: E402
from test_tabular_relational_calculations import field, join_spec, transform  # noqa: E402

HEADERS = {"sales": ["code", "quantity"], "catalog": ["sku", "price"], "rates": ["code", "rate"]}
ONE_TURN = "enable_chat_orchestration_one_turn"
LOOP = "enable_chat_orchestration_reactive_loop"


def _read(name):
    with open(os.path.join(str(APP_ROOT), name), encoding="utf-8") as handle:
        return handle.read()


def _program_with_three_faults():
    spec = join_spec()
    spec["datasets"].append({"alias": "rates", "document_id": "rates"})
    spec["steps"][0]["on"][0]["right"] = "catalog.missing_a"
    spec["steps"][1]["transform"] = transform(field("amount", expression={
        "op": "multiply", "left": {"source": "sales.missing_b"}, "right": {"source": "catalog.price"},
    }))
    return spec


def test_one_pass_over_a_program_returns_every_fault_it_finds():
    spec = _program_with_three_faults()
    # As before, a caller that asks for one fault gets the first and nothing else.
    with pytest.raises(TabularRelationalError) as first:
        normalize_relational_spec(spec)
    assert first.value.code == "relational_source_unused"

    found = relational_program_findings(spec, ["sales", "catalog", "rates"], HEADERS)
    assert sorted(error.code for error in found) == [
        "relational_column_missing", "relational_column_missing", "relational_source_unused",
    ]
    missing = [error for error in found if error.code == "relational_column_missing"]
    assert [error.detail["step_index"] for error in missing] == [0, 1]
    assert [error.feedback["missing_columns"] for error in missing] == [["catalog.missing_a"], ["sales.missing_b"]]
    # A program both checks accept has no finding, and one that cannot be read has the one.
    assert relational_program_findings(join_spec(), ["sales", "catalog"], HEADERS) == []
    unreadable = relational_program_findings({"version": "tabular-relate-v1"}, None, HEADERS)
    assert [error.detail["check"] for error in unreadable] == ["schema"]

    native = importlib.import_module("functions_orchestration_native_results")
    first_correction = native._safe_program_correction(found[0])
    others = native._pass_findings(found, first_correction)
    assert len(others) == 2 and all("program" not in item for item in others)
    # An unread table the author was already told about stands, so it is not said again.
    told = [{"category": "relational_source_unused"}]
    assert [item["category"] for item in native._pass_findings(found, None, told=told)] == [
        "relational_column_missing", "relational_column_missing",
    ]
    prompt = json.loads(native._prepared_program_prompt(
        "Approved request.", {"version": "tabular-calculation-context-v1"}, {"type": "object"},
        correction={**first_correction, "also": others, "program": spec},
    ))
    assert [item["category"] for item in prompt["other_rejections"]] == [item["category"] for item in others]
    assert "other_rejections" in prompt["instructions"]
    alone = json.loads(native._prepared_program_prompt(
        "Approved request.", {"version": "tabular-calculation-context-v1"}, {"type": "object"},
        correction={**first_correction, "program": spec},
    ))
    assert "other_rejections" not in alone and "other_rejections" not in alone["instructions"]
    # Two passes that found different things are two different findings.
    assert native._finding_identity({**first_correction, "also": others}) != native._finding_identity(first_correction)


def test_one_run_of_a_program_returns_every_step_the_data_refused():
    spec = {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "sales", "document_id": "sales"}, {"alias": "catalog", "document_id": "catalog"}],
        "steps": [{
            "id": "sold", "op": "derive", "input": "sales",
            "transform": transform(field("twice", expression={
                "op": "multiply", "left": {"source": "sales.quantity"}, "right": {"source": "sales.quantity"},
            })),
        }, {
            "id": "listed", "op": "derive", "input": "catalog",
            "transform": transform(field("squared", expression={
                "op": "multiply", "left": {"source": "catalog.price"}, "right": {"source": "catalog.price"},
            })),
        }, {
            "id": "matched", "op": "join", "left": "sold", "right": "listed",
            "how": "left", "cardinality": "many_to_one",
            "on": [{"left": "sales.code", "right": "catalog.sku"}],
        }],
        "result": "matched",
        "output": transform(field("code", "sales.code")),
    }
    sources = {"sales": b"code,quantity\n007,many\n", "catalog": b"sku,price\n007,cheap\n"}
    limits = TabularMergeLimits()

    def tables():
        return {
            item["alias"]: (lambda source=TabularMergeSource(
                item["document_id"], "source.csv", lambda raw=sources[item["document_id"]]: raw,
            ): read_tabular_source_records(source, limits=limits))
            for item in spec["datasets"]
        }

    refused = []
    with pytest.raises((TabularRelationalError, TabularTransformationEvaluationError)) as raised:
        calculate_relational_sources(spec, tables(), limits=limits, findings=refused)
    # Both derive steps are stated; the join that reads them is not evaluated.
    assert [error.detail["step_index"] for error in refused] == [0, 1]
    assert raised.value is refused[0]
    # Without the list the first refused step ends the run, as before.
    with pytest.raises((TabularRelationalError, TabularTransformationEvaluationError)) as single:
        calculate_relational_sources(spec, tables(), limits=limits)
    assert single.value.detail["step_index"] == 0

    native = importlib.import_module("functions_orchestration_native_results")
    first = native._safe_program_correction(refused[0])
    assert first["origin"] == "evaluation"
    assert [item["step_index"] for item in native._pass_findings(refused, first)] == [1]


def test_the_authors_calls_are_bounded_by_the_turns_budget():
    correction = importlib.import_module("functions_orchestration_correction")
    ledgers = importlib.import_module("functions_orchestration_turn_ledger")
    setting = correction.TURN_CALL_BUDGET_SETTING
    assert correction.turn_call_budget({}) == correction.turn_call_budget(None) == 48
    assert correction.turn_call_budget({setting: 6}) == 6
    # Only a whole number in range is a budget.
    for refused in (0, -1, 401, "6", 6.0, True, None):
        assert correction.turn_call_budget({setting: refused}) == 48
    ledger = ledgers.TurnLedger()
    assert correction.calls_left_in_turn(ledger, {setting: 3}) == 3
    planner = ledger.exchange("plan", "planner", 6)
    planner.call()
    author = ledger.exchange("step", "program_author", 24)
    author.call()
    author.call()
    # Every author's calls count against the one budget.
    assert correction.calls_left_in_turn(ledger, {setting: 3}) == 0
    assert correction.calls_left_in_turn(ledger, {setting: 2}) == 0
    assert correction.calls_left_in_turn(object(), {setting: 2}) == 2

    native = _read("functions_orchestration_native_results.py")
    assert "state[\"calls_used\"] + calls_left_in_turn(exchange.ledger, settings)" in native
    assert native.count("state[\"calls_used\"] >= calls_limit()") == 2
    assert "LOWERING_MAX_CALLS = 24" in native
    route = attempt_source()
    # From 1.0.223 a spent budget is also a reason a hold ends with its answer, decided after it.
    assert "decision, reason = None, 'turn_call_budget'" in route
    # The budget is read from the saved ledger by a reader that creates nothing.
    assert "_turn_calls_used(record, user_id, settings) >= turn_call_budget(settings)" in route


def test_the_author_is_shown_what_its_program_produced():
    native = importlib.import_module("functions_orchestration_native_results")
    calculated = {
        "records": [{"shelter": "A", "occupied": None}, {"shelter": "B", "occupied": None}],
        "columns": [{"name": "shelter"}, {"name": "occupied"}],
        "coverage": {
            "sources": [
                {"dataset": "capacity", "row_count": 4, "read_by_result": True},
                {"dataset": "occupancy", "row_count": 9, "read_by_result": True},
            ],
            "steps": [{"step_id": "latest", "operation": "aggregate", "row_count": 4}],
        },
    }
    profile = native._result_profile(calculated)
    assert profile["records_returned"] == 2
    assert profile["rows_read"] == [
        {"dataset": "capacity", "rows": 4, "read_by_result": True},
        {"dataset": "occupancy", "rows": 9, "read_by_result": True},
    ]
    assert profile["rows_after_each_step"] == [{"step_id": "latest", "row_count": 4}]
    assert profile["output_fields"] == [
        # From 0.261.549 a field of short text with few different values states them.
        {"name": "shelter", "records_without_a_value": 0, "different_values": 2,
         "values": [{"value": "A", "records": 1}, {"value": "B", "records": 1}]},
        # The case of the test run: every record without the value the question was about.
        {"name": "occupied", "records_without_a_value": 2, "different_values": 1},
    ]

    review = {
        "category": native.RESULT_REVIEW, "check": "result_profile", "step_index": 0,
        "origin": "review", "review": profile, "program": join_spec(),
    }
    prompt = json.loads(native._prepared_program_prompt(
        "Which shelters have space?", {"version": "tabular-calculation-context-v1"}, {"type": "object"},
        correction=review, earlier=[{"category": "relational_column_missing"}],
    ))
    assert prompt["result_review"] == profile and prompt["reviewed_program"] == join_spec()
    assert "rejected_program" not in prompt and "rejection" not in prompt
    assert '{"result_accepted": true}' in prompt["instructions"]
    assert prompt["earlier_rejections"] == [{"category": "relational_column_missing"}]
    # A saved review is restored; one without its profile is not.
    assert native._saved_correction_admissible(review) is True
    assert native._saved_correction_admissible({**review, "review": None}) is False
    # The same result is read once: its identity is what was produced, not the program.
    assert native._finding_identity(review) == native._finding_identity({**review, "program": {}})
    changed = {**review, "review": {**profile, "records_returned": 3}}
    assert native._finding_identity(review) != native._finding_identity(changed)


def test_a_turn_is_not_admitted_beside_an_attempt_of_the_turn_before(modules, monkeypatch):  # noqa: F811
    route = modules.route
    on = {LOOP: True, ONE_TURN: True}
    now = datetime.now(timezone.utc)
    recent, old = (now - timedelta(seconds=30)).isoformat(), (now - timedelta(hours=1)).isoformat()

    prepared = {"id": "run-2", "retry_of_run_id": "run-1", "server_continuation": True, "created_at": recent}
    assert route._server_start_pending(prepared) is True
    for not_pending in (
        {**prepared, "started_at": recent}, {**prepared, "completed_at": recent},
        {**prepared, "cancellation_requested_at": recent}, {**prepared, "created_at": old},
        {**prepared, "created_at": "not a time"}, {**prepared, "server_continuation": "true"},
        {key: value for key, value in prepared.items() if key != "server_continuation"}, None,
    ):
        assert route._server_start_pending(not_pending) is False

    # A reader of the failed attempt is told the turn goes on while the server's next attempt
    # is prepared and not yet started. One a person prepared and never started still does not count.
    failed = {"id": "run-1", "status": "failed", "conversation_id": "conversation-1", "latest_attempt_run_id": "run-2"}
    successors = {"run-2": prepared}
    monkeypatch.setattr(route, "get_orchestration_run", lambda run_id, *args, **kwargs: successors.get(run_id))
    assert route._turn_continuation(failed, None, "owner", on) == {"run_id": "run-2"}
    successors["run-2"] = {"id": "run-2", "retry_of_run_id": "run-1", "created_at": recent}
    assert route._turn_continuation(failed, None, "owner", on) is None

    listed = []
    monkeypatch.setattr(route, "list_conversation_runs", lambda *args, **kwargs: list(listed))
    live = {"reason_code": "execution_live"}
    monkeypatch.setattr(route, "recovery_projection", lambda run: run.get("_recovery") or {})
    decisions = {}
    monkeypatch.setattr(
        route, "_automatic_continuation",
        lambda run, recovery, user_id, settings: (decisions.get(run["id"]), None),
    )
    busy = lambda turn="turn-2": route._turn_in_progress("conversation-1", "owner", on, turn)
    assert busy() is None
    listed[:] = [{"id": "run-1", "turn_id": "turn-1", "status": route.PLAN_STATUS_RUNNING, "_recovery": live}]
    assert busy() == "attempt_running"
    # The same turn asking again (its own revision or reply) is never refused by itself.
    assert busy("turn-1") is None
    # A run still marked running whose lease has lapsed is not being worked on.
    listed[0]["_recovery"] = {}
    assert busy() is None
    listed[:] = [{**prepared, "turn_id": "turn-1", "status": "awaiting_approval"}]
    assert busy() == "attempt_prepared"
    listed[:] = [{"id": "run-1", "turn_id": "turn-1", "status": route.PLAN_STATUS_FAILED, "completed_at": recent}]
    assert busy() is None
    decisions["run-1"] = {"kind": "retry", "round": 1, "round_limit": 2}
    assert busy() == "attempt_decided"
    # A decision nothing acted on within the grace no longer holds the conversation.
    listed[0]["completed_at"] = old
    assert busy() is None
    listed[0].update(completed_at=recent, latest_attempt_run_id="run-2")
    assert busy() is None
    # Finished work, a setting that is off, a new conversation, and a list that cannot be read.
    listed[:] = [{"id": "run-1", "turn_id": "turn-1", "status": "completed", "completed_at": recent}]
    assert busy() is None
    listed[:] = [{"id": "run-1", "turn_id": "turn-1", "status": route.PLAN_STATUS_RUNNING, "_recovery": live}]
    assert route._turn_in_progress("conversation-1", "owner", {LOOP: True}, "turn-2") is None
    assert route._turn_in_progress("", "owner", on, "turn-2") is None

    def unreadable(*args, **kwargs):
        raise RuntimeError("storage")

    monkeypatch.setattr(route, "list_conversation_runs", unreadable)
    assert busy() is None

    source = attempt_source()
    assert "'code': 'turn_in_progress'" in source and "server_continuation=True," in source
    # An attempt the server could not start goes back to the person; a plan refused at
    # admission is left as it was, for their own retry. The function that starts every prepared
    # attempt calls it, and so does the one that finds an attempt too late to start (from 1.0.426).
    assert source.count("_release_server_continuation(") == 3 and "if not followed:" in source
    assert "_close_unstarted_run" not in source
    recovery = _read("functions_orchestration_recovery.py")
    assert "**({'server_continuation': True} if server_continuation is True else {})" in recovery
    page = os.path.join(str(APP_ROOT), "..", "v2_ui", "src", "lib", "orchestrationController.ts")
    with open(page, encoding="utf-8") as handle:
        controller = handle.read()
    assert "check < 14 && record" not in controller and "Date.now() < waitUntil && record" in controller


def test_the_turns_calls_are_counted_without_writing(modules, monkeypatch):  # noqa: F811
    route = modules.route
    record = {"id": "run-1", "conversation_id": "conversation-1", "turn_id": "turn-1"}
    ledger = {"entries": [{"kind": "call"}, {"kind": "finding"}, {"kind": "call"}]}
    reads = []
    monkeypatch.setattr(route, "read_turn_ledger", lambda *args: reads.append(args[1:]) or ledger)
    on = {"enable_chat_orchestration_turn_ledger": True}
    assert route._turn_calls_used(record, "owner", on) == 2
    assert reads == [("conversation-1", "owner", "turn-1")]
    # No ledger kept, no turn, nothing saved, or a store that cannot be read: none counted.
    assert route._turn_calls_used(record, "owner", {}) == 0
    assert route._turn_calls_used({"id": "run-1", "conversation_id": "conversation-1"}, "owner", on) == 0
    monkeypatch.setattr(route, "read_turn_ledger", lambda *args: None)
    assert route._turn_calls_used(record, "owner", on) == 0

    def unreadable(*args):
        raise RuntimeError("storage")

    monkeypatch.setattr(route, "read_turn_ledger", unreadable)
    assert route._turn_calls_used(record, "owner", on) == 0

    # A failed attempt the server would follow is not followed once the budget is spent.
    decision = {"kind": "retry", "recovery": "continue_attempt", "round": 1, "round_limit": 2}
    monkeypatch.setattr(route, "automatic_continuation", lambda *args, **kwargs: (decision, None))
    monkeypatch.setattr(route, "read_turn_ledger", lambda *args: ledger)
    failed = {**record, "status": route.PLAN_STATUS_FAILED}
    loop = {**on, LOOP: True}
    assert route._automatic_continuation(failed, {}, "owner", {**loop, "chat_orchestration_turn_call_budget": 3}) == (
        decision, None,
    )
    assert route._automatic_continuation(failed, {}, "owner", {**loop, "chat_orchestration_turn_call_budget": 2}) == (
        None, "turn_call_budget",
    )


def test_a_reader_of_run_history_does_not_prove_an_inherited_checkpoint(modules, monkeypatch):  # noqa: F811
    recovery = importlib.import_module("functions_orchestration_recovery")
    calls = []
    monkeypatch.setattr(
        recovery, "reconcile_checkpoints",
        lambda record, authorize, **options: calls.append(options) or record,
    )
    record = {"id": "run-2"}
    assert recovery.reconcile_for_reading(record, lambda: None) is record
    assert calls == [{"_defer_inherited_validation": True}]
    route = attempt_source()
    # Every reader of a saved run goes through it; only preparing a retry proves the checkpoint.
    assert "reconcile_checkpoints(" not in route and route.count("reconcile_for_reading(") >= 5
    assert "return {**run, 'recovery_blocked_code': exc.code}" in route
    assert "A listed run could not be reconciled with its saved progress." in route
    executor = _read("functions_orchestration_executor.py")
    assert "repeats_on_retry=True if _error_code(exc) == 'result_output_missing' else None" in executor


def test_a_tabular_requirement_names_only_what_its_step_reads():
    schema = importlib.import_module("functions_orchestration_schema")

    def plan(named, *, search_ids=("doc-a",)):
        return {"steps": [
            {"step_id": "read", "capability_id": "tabular_analyze", "arguments": {"document_ids": list(search_ids)}},
            {"step_id": "write", "capability_id": "compose",
             "inputs": {"rows": {"binding": {"step_id": "read", "output_name": "records"}}},
             "outputs": [{"name": "answer", "kind": "markdown-v1"}],
             "arguments": {"tabular_requirement": {"mode": "complete_records", "document_ids": list(named)}}},
        ]}

    narrowed, derived = schema.derive_plan_defaults(plan(["doc-a", "doc-b"]))
    assert "tabular_requirement_sources" in derived
    assert narrowed["steps"][1]["arguments"]["tabular_requirement"]["document_ids"] == ["doc-a"]
    # Nothing to narrow, and nothing the step reads: left for the validator to say.
    for named in (["doc-a"], ["doc-b"], []):
        same, derived = schema.derive_plan_defaults(plan(named))
        assert "tabular_requirement_sources" not in derived
        assert same["steps"][1]["arguments"]["tabular_requirement"]["document_ids"] == named

    source = _read("functions_orchestration_schema.py")
    for told in (
        "'outputs_this_step_declares'", "'tabular_requirement_document_ids_without_complete_records'",
        "'document_ids_whose_complete_records_are_bound'", "'tabular_document_ids_read_upstream_of_this_step'",
    ):
        assert told in source


def test_the_resolvers_question_goes_to_the_planner():
    route = attempt_source()
    assert "resolution['open_question'] = resolution['clarification']" in route
    assert "code='resolver_question_given_to_planner'" in route
    # The resolver no longer ends a turn with a question of its own.
    assert "'properties': {'clarification': {'type': 'string', 'title': question}}" not in route
    planner = _read("functions_orchestration_planner.py")
    assert "request_resolution.open_question" in planner


def test_the_records_added_for_the_next_run_are_written():
    execution = _read("functions_orchestration_execution.py")
    assert "A reply cut at its output budget was asked for again with a larger one." in execution
    assert "'refusal_kind'" in execution or '"refusal_kind"' in execution
    route = attempt_source()
    for record in (
        "The next attempt was prepared and admitted.", "Execution admission refused a changed conversation.",
        "An attempt the server could not start was left for the person.",
        "A new request waited on the turn before it.",
    ):
        assert record in route
    assert "release_wait_ms=" in route and "prepare_ms=" in route and "**timings," in route and "'admission_ms'" in route
    assert "'calculation_authoring'" in route and "'answer_check'" in route
    composition = _read("functions_orchestration_composition.py")
    assert "f'requirement_{status}_count'" in composition
    comparison = _read("functions_document_comparison.py")
    assert "**_comparison_log_place()," in comparison
    context = importlib.import_module("functions_orchestration_context")
    error = context.ConversationContextError("changed", reason="message_changed", role="assistant")
    assert (error.reason, error.role, str(error)) == ("message_changed", "assistant", "changed")
    assert context.ConversationContextError("changed").reason is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
