#!/usr/bin/env python3
# test_orchestration_output_wait_limit.py
"""
Functional test for the limit on waiting for a file nothing is working on.
Version: 1.0.42
Implemented in: 1.0.19

This test ensures that a file step's file that has been due for an attempt, with no live lease
and no retry still to come, for longer than two of its leases is failed with
``output_wait_limit``, and that its step fails with the same code for the run's next attempt to
be decided (item 70 of ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md). A file whose attempt holds a
live lease, or that waits out a retry delay, is working and is never failed by the limit, and
the run's own deadline still comes first. It checks the record of what a waiting run waits on
(the wait's kind and the file's hashed key, since when, who holds the claim of its attempt and
which attempt), that it holds no name, content or identifier of the person, and that each field
reaches telemetry as its value. The real output store and rendering service run with storage
doubled, from the output lifecycle harness.

From 1.0.42 the file's run is part of the rule: a live execution lease on the run holds the
file, and the end of the run's last lease can start the clock later. The run here never holds
a lease, so these cases are the file's own; test_orchestration_output_wait_run_lease.py covers
the run's part.
"""

import hashlib
import importlib
import logging
import os
import sys
from datetime import timedelta

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_output_lifecycle import lifecycle, production_modules  # noqa: E402,F401 (fixtures)
from functions_orchestration_output_store import (  # noqa: E402
    OUTPUT_FAILURE_MESSAGES, OutputConflictError, parse_time,
)
import functions_orchestration_output_wait as output_wait  # noqa: E402
from functions_orchestration_rendering import render_failure_code  # noqa: E402


WAIT_STAGES = (output_wait.STAGE_WAIT_STARTED, output_wait.STAGE_WAIT_LIMIT)


def _wait_records(monkeypatch):
    """The records the wait writes, read where it imports its log function."""
    telemetry = importlib.import_module("functions_appinsights")
    logs = []

    def record(message, **kwargs):
        if (kwargs.get("extra") or {}).get("stage") in WAIT_STAGES:
            logs.append((message, kwargs))

    monkeypatch.setattr(telemetry, "log_event", record)
    return logs, telemetry


def test_a_file_nothing_works_on_fails_at_its_wait_limit_and_says_what_it_waited_on(lifecycle, monkeypatch):
    print("Testing a file nothing works on...")
    logs, telemetry = _wait_records(monkeypatch)
    output = lifecycle.prepare()
    output_id = output["output_id"]
    assert lifecycle.raw(output)["state"] == "waiting"
    limit = output_wait.output_wait_limit_seconds(lifecycle.service.store.lease_seconds)
    assert limit == 2 * 10
    lifecycle.now += timedelta(seconds=limit)
    assert lifecycle.service.read(output_id)["state"] == "waiting"
    assert logs == []
    lifecycle.now += timedelta(seconds=1)
    failed = lifecycle.service.read(output_id)
    assert failed["state"] == "failed" and failed["error_code"] == "output_wait_limit"
    assert failed["can_retry"] is False and failed["next_retry_at"] is None
    assert OUTPUT_FAILURE_MESSAGES["output_wait_limit"]
    # Read again: failed once, recorded once.
    assert lifecycle.service.read(output_id)["error_code"] == "output_wait_limit"
    ((message, kwargs),) = logs
    assert message == "[ORCHESTRATION_OUTPUT] A file nothing worked on reached its wait limit."
    assert kwargs["level"] == logging.WARNING
    extra = kwargs["extra"]
    assert {key: extra[key] for key in (
        "stage", "wait_kind", "output_format", "output_state", "claim_holder", "lease_live",
        "lease_remaining_seconds", "waited_seconds", "due_seconds", "wait_limit_seconds",
        "run_attempt", "retry_due_seconds", "run_lease_live", "run_lease_ended_seconds",
    )} == {
        "stage": "output_wait_limit_reached", "wait_kind": "orchestration_output", "output_format": "json",
        "output_state": "waiting", "claim_holder": "none", "lease_live": False,
        "lease_remaining_seconds": None, "waited_seconds": 21, "due_seconds": 21, "wait_limit_seconds": 20,
        "run_attempt": 1, "retry_due_seconds": None,
        # This harness's run holds no lease and has no write time: it adds nothing to the wait.
        "run_lease_live": False, "run_lease_ended_seconds": None,
    }
    assert extra["output_id_hash"] == hashlib.sha256(output_id.encode("utf-8")).hexdigest()
    for private in (output_id, "json_file", "owner", "conversation-1", "run-1"):
        assert private not in str(extra), private
    # Each field reaches telemetry as its value.
    properties = telemetry._build_logger_extra(message, extra)
    for key, value in extra.items():
        if value is not None and not key.endswith("_hash"):
            assert properties.get(f"sc_{key}") == value, key
    assert properties["sc_output_id_hash"] == extra["output_id_hash"]
    # Its step fails with the same code, which the planner's revision is given.
    assert render_failure_code("output_wait_limit") == "output_wait_limit"
    schema = lifecycle.modules.schema
    assert schema.build_failure("output_wait_limit")["code"] == "output_wait_limit"
    assert not schema.failure_is_transient(schema.build_failure("output_wait_limit"))
    print("Test passed!")


def test_a_file_that_waits_out_a_retry_or_holds_a_live_lease_is_working(lifecycle, monkeypatch):
    print("Testing files that something works on...")
    logs, _telemetry = _wait_records(monkeypatch)
    output = lifecycle.prepare()
    lifecycle.failures["json"] = [TimeoutError("PRIVATE transport failure")]
    assert lifecycle.run(output)["state"] == "retry_scheduled"
    retry_at = parse_time(lifecycle.raw(output)["next_retry_at"])
    # Before its retry is due, however long ago the file was made, it is waited for.
    lifecycle.now = retry_at - timedelta(seconds=1)
    assert lifecycle.service.read(output["output_id"])["state"] == "retry_scheduled"
    lifecycle.now = retry_at + timedelta(seconds=20)
    assert lifecycle.service.read(output["output_id"])["state"] == "retry_scheduled"
    lifecycle.now = retry_at + timedelta(seconds=21)
    assert lifecycle.service.read(output["output_id"])["error_code"] == "output_wait_limit"

    # A claimed attempt renews its lease: working, however long it takes.
    claimed = lifecycle.prepare("csv")
    store = lifecycle.service.store
    started = lifecycle.now
    claim = store.claim_due(claimed["output_id"], worker_id="worker-1")
    assert claim is not None
    for _renewal in range(4):
        lifecycle.now += timedelta(seconds=9)
        assert lifecycle.service.read(claimed["output_id"])["state"] == "rendering"
        store.renew(claim)
    # The worker is lost: its lease ends, and nothing claims the file for the whole limit.
    ended = parse_time(store.get(claimed["output_id"])["lease"]["expires_at"])
    assert ended == started + timedelta(seconds=36 + 10)
    lifecycle.now = ended + timedelta(seconds=20)
    assert lifecycle.service.read(claimed["output_id"])["state"] == "rendering"
    lifecycle.now = ended + timedelta(seconds=21)
    assert lifecycle.service.read(claimed["output_id"])["error_code"] == "output_wait_limit"
    # The scheduler's worker claimed it outside any claim of the run.
    assert [kwargs["extra"]["claim_holder"] for _message, kwargs in logs] == ["none", "worker_claim"]
    print("Test passed!")


def test_the_deadline_comes_first_and_a_claim_made_meanwhile_keeps_the_file(lifecycle, monkeypatch):
    print("Testing the order of the run's deadline and the wait limit...")
    logs, _telemetry = _wait_records(monkeypatch)
    late = lifecycle.prepare()
    lifecycle.now = lifecycle.deadline + timedelta(seconds=1)
    assert lifecycle.service.read(late["output_id"])["error_code"] == "output_deadline_exceeded"

    lifecycle.now = lifecycle.deadline - timedelta(minutes=30)
    kept = lifecycle.prepare("csv")
    lifecycle.now += timedelta(seconds=21)
    store = lifecycle.service.store

    def claimed_meanwhile(*_args, **_kwargs):
        raise OutputConflictError()

    monkeypatch.setattr(store, "fail", claimed_meanwhile)
    assert lifecycle.service.read(kept["output_id"])["state"] == "waiting"
    assert logs == []
    print("Test passed!")


def test_who_holds_the_claim_and_when_a_file_was_due():
    print("Testing the claim holder and the due time...")
    now = parse_time("2030-01-01T00:10:00+00:00")
    lease = {"token": "lease", "expires_at": "2030-01-01T00:09:00+00:00", "run_claim_id": "claim-2"}
    record = {"state": "rendering", "lease": lease, "updated_at": "2030-01-01T00:08:00+00:00"}
    run = {"execution_lease": {"token": "run-lease", "claim_id": "claim-2"}}
    assert output_wait.claim_holder(record, run) == "this_run_claim"
    assert output_wait.claim_holder(record, {"execution_lease": {"token": "t", "claim_id": "claim-3"}}) == (
        "earlier_run_claim"
    )
    # A released run keeps its last claim on the submission it was continued under.
    assert output_wait.claim_holder(record, {"continuation_submission": {"claim_id": "claim-2"}}) == "this_run_claim"
    assert output_wait.claim_holder(record, None) == "unknown"
    assert output_wait.claim_holder({**record, "lease": {**lease, "run_claim_id": None}}, run) == "worker_claim"
    assert output_wait.claim_holder({**record, "lease": None}, run) == "none"
    # Due since the latest of its last write, its lease's end and its retry time, with a run that
    # released its last lease before all of them (from 1.0.42 the run is part of the rule; see
    # test_orchestration_output_wait_run_lease.py).
    idle_run = {"execution_lease": None, "updated_at": "2030-01-01T00:05:00+00:00"}
    assert output_wait.output_due_since(record, now, run=idle_run) == parse_time(lease["expires_at"])
    live = {**record, "lease": {**lease, "expires_at": "2030-01-01T00:11:00+00:00"}}
    assert output_wait.output_due_since(live, now, run=idle_run) is None
    waiting = {"state": "retry_scheduled", "next_retry_at": "2030-01-01T00:12:00+00:00"}
    assert output_wait.output_due_since(waiting, now, run=idle_run) is None
    for state in ("completed", "failed", "cancelled"):
        assert output_wait.output_due_since({**record, "state": state}, now, run=idle_run) is None
    # Due for 60 seconds: past the limit of two 29-second leases, not of two 30-second ones.
    assert output_wait.output_wait_limit_reached(record, now, run=idle_run, lease_seconds=29) is True
    assert output_wait.output_wait_limit_reached(record, now, run=idle_run, lease_seconds=30) is False
    print("Test passed!")


def test_the_step_records_what_it_starts_waiting_on_once():
    print("Testing where a file step records its wait...")
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app")
    with open(os.path.join(root, "functions_orchestration_executor.py"), encoding="utf-8") as handle:
        executor = handle.read()
    step = executor[executor.index("def _render_dependency_step("):executor.index("def resume_native_dependency_step(")]
    # Only when the step starts waiting, not each time a saved wait is read again.
    assert "if saved_result is None:\n            _log_output_wait_started(" in step
    assert executor.count("_log_output_wait_started(") == 2
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
