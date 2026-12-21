#!/usr/bin/env python3
# test_orchestration_turn_ledger.py
"""
Functional test for the turn ledger's record, its store and the exchange.
Version: 1.0.161
Implemented in: 0.261.501
The summary counts findings given with a closer look (closer_look_count) from: 1.0.161

This test ensures that the turn ledger records one turn's entries in order under one saved
record, that an entry can hold only server codes, counts, identifiers and digests, that an
exchange applies the one correction rule and records every call and finding, that two writers
of one turn keep each other's entries, that a ledger which cannot be read or saved never
fails the turn, and that the ledger is saved only while its setting is on.
"""

import os
import sys
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ServiceRequestError

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.m365 import CosmosContainer  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_orchestration_correction import finding_identity  # noqa: E402
from functions_orchestration_turn_ledger import (  # noqa: E402
    TURN_LEDGER_MAX_ENTRIES, Exchange, TurnLedger, bind_ledger_scope, current_ledger, delete_turn_ledgers,
    ledger_entry,
    ledger_of, ledger_scope, open_turn_ledger, read_turn_ledger, record_in_step, turn_ledger_enabled,
    turn_ledger_id,
)

ledger_module = sys.modules[TurnLedger.__module__]

CONVERSATION, USER, TURN = "conversation-1", "owner", "turn-1"
FIRST = finding_identity({"rule": "column_missing", "step_index": 1})
SECOND = finding_identity({"rule": "column_missing", "step_index": 2})


@pytest.fixture
def logged(monkeypatch):
    records = []
    monkeypatch.setattr(
        ledger_module, "log_event", lambda message, **kwargs: records.append((message, kwargs.get("extra") or {})),
    )
    return records


def container():
    return CosmosContainer(partition_field="conversation_id")


def saved(store):
    return store.items[(CONVERSATION, turn_ledger_id(CONVERSATION, USER, TURN))]


def test_an_entry_holds_codes_counts_identifiers_and_digests_only():
    entry = ledger_entry(
        "step", "program_author", "finding", run_id="run-1", step_id="compute",
        capability_id="tabular_analyze", code="relational_column_missing", rule="column_missing",
        identity=FIRST, new=True, calls=1, reply_budget=8192, reused=False,
        artifact={"kind": "program", "digest": FIRST, "key": "lowering:abc"},
    )
    assert entry["phase"] == "step" and entry["identity"] == FIRST and entry["artifact"]["kind"] == "program"
    # An absent fact is left out, not stored as empty.
    assert "rule" not in ledger_entry("plan", "planner", "call", rule=None)
    for phase, author, kind, facts in (
        ("planning", "planner", "call", {}),
        ("plan", "the model", "call", {}),
        ("plan", "planner", "note", {}),
        ("plan", "planner", "finding", {"code": "The plan does not use all selected documents."}),
        ("plan", "planner", "finding", {"identity": "not a digest"}),
        ("plan", "planner", "finding", {"new": "yes"}),
        ("plan", "planner", "call", {"calls": -1}),
        ("plan", "planner", "call", {"calls": True}),
        ("plan", "planner", "finding", {"message": "PRIVATE"}),
        ("plan", "planner", "finding", {"artifact": {"kind": "plan", "digest": FIRST, "content": "PRIVATE"}}),
        ("plan", "planner", "finding", {"artifact": {"kind": "plan", "digest": "short"}}),
    ):
        with pytest.raises(ValueError):
            ledger_entry(phase, author, kind, **facts)
    # An empty value is no value: it is left out, and it is not a fact that did not fit.
    assert ledger_entry("step", "server", "ended", step_id="", code="") == {
        "phase": "step", "author": "server", "kind": "ended",
    }
    # Recording is not strict about facts: the one that does not fit is left out and counted.
    lenient = ledger_entry(
        "plan", "planner", "finding", strict=False, code="plan_structure_invalid",
        rule="steps[2].arguments", message="PRIVATE", identity=FIRST,
    )
    assert lenient == {
        "phase": "plan", "author": "planner", "kind": "finding", "code": "plan_structure_invalid",
        "identity": FIRST, "unrecorded": 2,
    }
    with pytest.raises(ValueError):
        ledger_entry("plan", "planner", "note", strict=False)


def test_a_turn_has_one_saved_record_and_its_entries_keep_their_order():
    store = container()
    ledger = TurnLedger.open(CONVERSATION, USER, TURN, container=store)
    record = saved(store)
    assert (record["record_type"], record["version"], record["entries"]) == ("turn_ledger", 1, [])
    assert (record["conversation_id"], record["user_id"], record["turn_id"]) == (CONVERSATION, USER, TURN)
    assert ledger.saved is True

    first = ledger.append("plan", "planner", "call", attempt=1)
    second = ledger.append("attempt", "server", "started", run_id="run-1", attempt=1)
    assert (first["seq"], second["seq"]) == (1, 2) and first["at"] <= second["at"]
    # Every entry is saved as it is recorded, so a turn interrupted here has lost nothing.
    assert [entry["kind"] for entry in saved(store)["entries"]] == ["call", "started"]
    assert ledger.entries() == saved(store)["entries"]
    assert ledger.entries(kind="started") == [second] and ledger.entries(run_id="run-1") == [second]
    assert len(store.items) == 1

    # A turn opened again continues the same record.
    resumed = TurnLedger.open(CONVERSATION, USER, TURN, container=store)
    assert resumed.entries() == ledger.entries()
    entry = resumed.append("attempt", "server", "ended", run_id="run-1", outcome="completed")
    assert entry["seq"] == 3


def test_an_exchange_applies_the_correction_rule_and_records_it():
    ledger = TurnLedger()
    exchange = ledger.exchange(
        "step", "program_author", 3, run_id="run-1", step_id="compute", capability_id="tabular_analyze",
    )
    one, two = {"check": "column_missing", "step_index": 1}, {"check": "column_missing", "step_index": 2}
    assert exchange.call(reply_budget=4000) == 1
    assert exchange.finding(one, code="relational_spec_invalid", rule="column_missing") == (True, True)
    assert exchange.call() == 2
    # The same finding again is not progress: its author is not asked a third time.
    assert exchange.finding(one, code="relational_spec_invalid", rule="column_missing") == (False, False)
    assert exchange.told(two) is True
    assert exchange.call() == 3
    # A new finding at the ceiling is recorded, and the author is not asked again.
    three = {"check": "source_unused"}
    assert exchange.finding(three) == (True, False)
    # A finding its author cannot act on is never sent back.
    assert exchange.finding({"check": "reader_required"}, correctable=False) == (True, False)

    recorded = ledger.entries()
    assert [entry["kind"] for entry in recorded] == [
        "call", "finding", "call", "finding", "finding", "call", "finding", "finding",
    ]
    assert [entry.get("outcome") for entry in recorded if entry["kind"] == "finding"] == [
        "asked_again", "repeated", "asked_again", "ceiling", "not_correctable",
    ]
    assert [entry["attempt"] for entry in recorded if entry["kind"] == "call"] == [1, 2, 3]
    assert recorded[0]["reply_budget"] == 4000 and recorded[0]["ceiling"] == 3
    assert all(
        (entry["run_id"], entry["step_id"], entry["capability_id"]) == ("run-1", "compute", "tabular_analyze")
        for entry in recorded
    )
    assert recorded[1]["identity"] == finding_identity(one) and recorded[1]["new"] is True
    assert recorded[3]["identity"] == recorded[1]["identity"] and recorded[3]["new"] is False
    # What an author is told never reaches the record. Its identity does.
    assert "column_missing" not in repr([entry["identity"] for entry in recorded if "identity" in entry])

    # What a checkpoint keeps restores the exchange: its calls and what its author was given.
    state = exchange.state()
    assert state == {"calls": 3, "given": [
        finding_identity(one), finding_identity(one), finding_identity(two), finding_identity(three),
        finding_identity({"check": "reader_required"}),
    ]}
    restored = Exchange(ledger, "step", "program_author", 6, calls=state["calls"], given=state["given"])
    assert restored.finding(two) == (False, False)
    assert restored.call(calls=5) == 5 and restored.call() == 6
    # A finding carried from an earlier attempt is in the first message, so it was given.
    later = Exchange(ledger, "step", "program_author", 6, run_id="run-2", step_id="compute")
    carried = later.carried(one, code="relational_spec_invalid")
    later.call()
    assert later.finding(one) == (False, False) and carried == finding_identity(one)
    assert [entry["outcome"] for entry in ledger.entries(run_id="run-2") if "outcome" in entry] == [
        "carried", "repeated",
    ]
    # An exchange with no ledger records in memory, by the same code.
    unrecorded = Exchange(None, "plan", "planner", 1)
    assert unrecorded.call() == 1 and unrecorded.told({"rule": "x"}) is False
    assert len(unrecorded.ledger.entries()) == 2 and unrecorded.ledger.saved is False


def test_two_writers_of_one_turn_keep_each_others_entries():
    store = container()
    planning = TurnLedger.open(CONVERSATION, USER, TURN, container=store)
    running = TurnLedger.open(CONVERSATION, USER, TURN, container=store)
    planning.append("plan", "planner", "call")
    # ``running`` still holds the record as it was before that entry.
    running.append("attempt", "server", "started", run_id="run-1")
    planning.append("plan", "planner", "finding", identity=FIRST, new=True)
    kinds = [(entry["seq"], entry["kind"]) for entry in saved(store)["entries"]]
    assert kinds == [(1, "call"), (2, "started"), (3, "finding")]
    assert planning.entries() == saved(store)["entries"]


def test_recording_never_fails_the_turn(logged):
    store = container()
    ledger = TurnLedger.open(CONVERSATION, USER, TURN, container=store)
    ledger.append("plan", "planner", "call")

    def unavailable(*args, **kwargs):
        raise ServiceRequestError("PRIVATE storage endpoint")

    store.replace_item = unavailable
    kept = ledger.append("plan", "planner", "finding", identity=FIRST, new=True)
    assert kept["seq"] == 2 and len(ledger.entries()) == 2
    assert len(saved(store)["entries"]) == 1 and ledger.summary()["ledger_saved"] is False
    assert logged[-1][0].endswith("The turn ledger could not be saved. The entry is kept in memory.")
    assert logged[-1][1]["error_type"] == "ServiceRequestError" and "PRIVATE" not in repr(logged)
    # When storage answers again the next entry carries the kept one with it.
    del store.replace_item
    ledger.append("plan", "planner", "call")
    assert [entry["seq"] for entry in saved(store)["entries"]] == [1, 2, 3]
    assert ledger.summary()["ledger_saved"] is True

    # An entry outside the vocabulary is logged and left out. Nothing is raised.
    entry = ledger.append("plan", "planner", "note")
    assert entry is None
    assert logged[-1][0].endswith("An entry outside the ledger vocabulary was not recorded.")
    partial = ledger.append("plan", "planner", "finding", rule="steps[2].arguments", code="plan_invalid")
    assert partial["code"] == "plan_invalid" and partial["unrecorded"] == 1 and "rule" not in partial
    assert logged[-1][1]["unrecorded"] == 1 and "steps[2]" not in repr(logged)

    # A record that cannot be opened leaves a ledger that still records, in memory.
    broken = container()
    broken.read_item = unavailable
    in_memory = TurnLedger.open(CONVERSATION, USER, TURN, container=broken)
    entry = in_memory.append("plan", "planner", "call")
    assert entry["seq"] == 1 and broken.items == {}
    assert in_memory.saved is False
    # A ledger with no turn at all records in memory too.
    entry = TurnLedger().append("plan", "planner", "call")
    assert entry["seq"] == 1
    assert TurnLedger(container=store).container is None


def test_a_record_that_is_not_this_turns_own_is_not_used(logged):
    store = container()
    item_id = turn_ledger_id(CONVERSATION, USER, TURN)
    store.create_item(body={
        "id": item_id, "record_type": "turn_ledger", "conversation_id": CONVERSATION,
        "user_id": "someone-else", "turn_id": TURN, "entries": [{"kind": "finding", "author": "planner"}],
    })
    ledger = TurnLedger.open(CONVERSATION, USER, TURN, container=store)
    assert ledger.entries() == [] and ledger.container is None
    ledger.append("plan", "planner", "call")
    assert store.items[(CONVERSATION, item_id)]["user_id"] == "someone-else"
    assert len(store.items[(CONVERSATION, item_id)]["entries"]) == 1
    assert any("did not belong to its turn" in message for message, _extra in logged)
    assert read_turn_ledger(store, CONVERSATION, USER, TURN) is None
    assert turn_ledger_id(CONVERSATION, USER, TURN) != turn_ledger_id(CONVERSATION, "someone-else", TURN)


def test_a_full_ledger_stops_recording_and_says_so(monkeypatch, logged):
    monkeypatch.setattr(ledger_module, "TURN_LEDGER_MAX_ENTRIES", 3)
    store = container()
    ledger = TurnLedger.open(CONVERSATION, USER, TURN, container=store)
    for _call in range(3):
        entry = ledger.append("plan", "planner", "call")
        assert entry is not None
    entry = ledger.append("plan", "planner", "call")
    assert entry is None
    entry = ledger.append("plan", "planner", "call")
    assert entry is None
    assert len(ledger.entries()) == 3 and ledger.truncated is True
    assert saved(store)["truncated"] is True and len(saved(store)["entries"]) == 3
    assert sum(1 for message, _extra in logged if "ledger is full" in message) == 1
    reopened = TurnLedger.open(CONVERSATION, USER, TURN, container=store)
    assert reopened.truncated is True
    assert TURN_LEDGER_MAX_ENTRIES == 600


def test_the_summary_is_counts_and_the_owner_reads_the_saved_record(logged):
    store = container()
    ledger = TurnLedger.open(CONVERSATION, USER, TURN, container=store)
    planner = ledger.exchange("plan", "planner", 6)
    planner.call()
    planner.told({"rule": "invalid_plan_work"}, code="plan_structure_invalid", rule="invalid_plan_work")
    planner.call()
    ledger.append("plan", "planner", "ended", outcome="plan", attempt=2, count=1)
    ledger.append("attempt", "server", "started", run_id="run-1", attempt=1)
    author = ledger.exchange("step", "program_author", 2, run_id="run-1", step_id="compute")
    author.call()
    author.told({"check": "column_missing"})
    author.call()
    author.told({"check": "column_missing"})
    for outcome in ("applied", "recovered"):
        ledger.append(
            "step", "server", "recovery", run_id="run-1", step_id="draft",
            recovery="accept_partial_input", outcome=outcome,
        )
    ledger.append("step", "server", "recovery", run_id="run-1", step_id="draft", outcome="stalled")
    ledger.append("step", "server", "ended", run_id="run-1", step_id="read", outcome="completed", calls=3)
    ledger.append("step", "server", "ended", run_id="run-1", step_id="compute", outcome="failed", calls=2)
    ledger.append("attempt", "server", "ended", run_id="run-1", outcome="failed", code="native_execution_failed")
    assert ledger.summary() == {
        "entry_count": 15, "call_count": 4, "planner_call_count": 2, "program_author_call_count": 2,
        "step_request_count": 5, "finding_count": 3, "observation_count": 0, "new_finding_count": 2,
        "repeated_finding_count": 1, "asked_again_count": 2, "ceiling_count": 0, "closer_look_count": 0,
        # From 0.261.549: these three findings name a rule and hold nothing to act on, and the
        # failed step's author was asked again, so no failed step went without a correction.
        "finding_without_detail_count": 3, "failed_step_without_correction_count": 0,
        # From 1.0.230: outputs a step made are counted on their own, never as told.
        "output_count": 0, "attempt_count": 1,
        "step_count": 2, "failed_step_count": 1, "recovery_count": 1, "recovered_count": 1,
        "last_attempt_outcome": "failed",
        # From 1.0.255: what the turn's last reply listed, when it had no answer to give.
        "ended_failed_results_shown_count": 0, "ended_failed_results_withheld_count": 0,
        "ended_failed_results_not_readable_count": 0,
        "last_attempt_code": "native_execution_failed", "ledger_truncated": False, "ledger_saved": True,
    }
    assert ledger.calls("planner") == 2 and ledger.calls() == 4

    ledger.log_summary("failed")
    message, extra = logged[-1]
    assert message == "[ORCHESTRATION_LEDGER] Turn recorded."
    assert extra["turn_outcome"] == "failed" and extra["call_count"] == 4 and extra["stage"] == "turn_ledger"
    ledger.log_summary("Not A Code")
    assert "turn_outcome" not in logged[-1][1]

    exported = read_turn_ledger(store, CONVERSATION, USER, TURN)
    assert exported["entries"] == ledger.entries() and exported["truncated"] is False
    assert set(exported) == {
        "turn_id", "conversation_id", "version", "created_at", "updated_at", "truncated", "entries",
    }
    # Only the person whose turn it is reads it.
    assert read_turn_ledger(store, CONVERSATION, "someone-else", TURN) is None
    assert read_turn_ledger(store, CONVERSATION, USER, "another-turn") is None


def test_the_ledger_is_saved_only_while_its_setting_is_on(logged):
    on = {"enable_chat_orchestration_turn_ledger": True}
    assert turn_ledger_enabled(on) is True
    for settings in ({}, None, {"enable_chat_orchestration_turn_ledger": "true"}):
        assert turn_ledger_enabled(settings) is False
        store = container()
        ledger = open_turn_ledger(settings, store, CONVERSATION, USER, TURN)
        ledger.append("plan", "planner", "call")
        # The same code records, in memory: nothing is written and nothing is read.
        assert store.items == {} and ledger.saved is False and len(ledger.entries()) == 1

    store = container()
    ledger = open_turn_ledger(on, store, CONVERSATION, USER, TURN)
    ledger.append("plan", "planner", "call")
    assert ledger.saved is True and len(saved(store)["entries"]) == 1
    # A turn that is not known, or no store, is recorded in memory.
    assert open_turn_ledger(on, store, CONVERSATION, USER, None).saved is False
    assert open_turn_ledger(on, None, CONVERSATION, USER, TURN).saved is False

    def malformed(*_args, **_kwargs):
        raise KeyError("PRIVATE")

    unreadable = container()
    unreadable.read_item = malformed
    fallback = open_turn_ledger(on, unreadable, CONVERSATION, USER, TURN)
    entry = fallback.append("plan", "planner", "call")
    assert fallback.saved is False and entry["seq"] == 1
    assert logged[-1][1]["error_type"] == "KeyError" and "PRIVATE" not in repr(logged)


def test_a_deleted_conversations_ledgers_go_with_it(logged):
    store = container()
    TurnLedger.open(CONVERSATION, USER, TURN, container=store).append("plan", "planner", "call")
    TurnLedger.open(CONVERSATION, USER, "turn-2", container=store).append("plan", "planner", "call")
    TurnLedger.open(CONVERSATION, "someone-else", TURN, container=store).append("plan", "planner", "call")
    run = store.create_item(body={"id": "run-1", "conversation_id": CONVERSATION, "user_id": USER})
    rows = [dict(item) for item in store.items.values()]
    assert delete_turn_ledgers(store, CONVERSATION, USER, [*rows, None, {"record_type": "turn_ledger"}]) == 2
    # Only this person's ledgers of this conversation are removed. Its runs are not touched.
    left = sorted((item.get("record_type") or "run", item["user_id"]) for item in store.items.values())
    assert left == [("run", USER), ("turn_ledger", "someone-else")] and run["id"] == "run-1"
    # Already gone is not an error, and a store that refuses is logged and never raises.
    assert delete_turn_ledgers(store, CONVERSATION, USER, rows) == 0

    def unavailable(*_args, **_kwargs):
        raise ServiceRequestError("PRIVATE storage endpoint")

    store.delete_item = unavailable
    assert delete_turn_ledgers(store, CONVERSATION, USER, rows) == 0
    assert logged[-1][0].endswith("A turn ledger of a deleted conversation could not be removed.")
    assert "PRIVATE" not in repr(logged)


def test_work_inside_a_step_records_at_the_place_its_executor_bound():
    context = SimpleNamespace()
    ledger = ledger_of(context)
    # The same ledger every time, and one in memory for a context that had none.
    assert ledger_of(context) is ledger and ledger.saved is False
    assert isinstance(ledger_of(None), TurnLedger)

    place = bind_ledger_scope(ledger, run_id="run-1")
    context.ledger_place = place
    place.update(step_id="inspect", capability_id="action_invoke")
    finding = {"error_code": "action_function_call_missing"}
    entry = record_in_step(context, "action_model", "finding", finding, code="action_function_call_missing")
    assert (entry["run_id"], entry["step_id"], entry["capability_id"]) == ("run-1", "inspect", "action_invoke")
    assert entry["identity"] == finding_identity(finding) and entry["phase"] == "step"
    scoped, where = current_ledger()
    assert scoped is ledger and where == {"run_id": "run-1", "step_id": "inspect", "capability_id": "action_invoke"}
    # The next step's entries are placed there, without rebinding.
    place.update(step_id="answer", capability_id="compose")
    assert current_ledger()[1]["step_id"] == "answer"

    other = TurnLedger()
    with ledger_scope(other, run_id="run-2") as inner:
        assert inner is other and current_ledger() == (other, {"run_id": "run-2"})
    assert current_ledger()[0] is ledger


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
