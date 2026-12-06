#!/usr/bin/env python3
# test_orchestration_output_wait_run_lease.py
"""
Functional test for the output wait honouring a live run lease.
Version: 1.0.42
Implemented in: 1.0.42

This test ensures that a prepared file whose run holds a live execution lease is never failed
with ``output_wait_limit``, however long its own record has been due. In the sixteenth test run
a Word file was failed 259 seconds after it became due, against a 240-second limit, while its
run was still busy in a parallel step's answer check: the scheduler defers a file whose run is
held, so nothing could have claimed it. Once the run's lease ends, released or run out with no
successor, and nothing claims the file for the limit, the file is failed. The wait is measured
from the later of the moment the file became due and the end of the last lease on the file or
its run. A live claim on the file still counts. The rule is applied where the failure is
written, so a claim of the run made after a read decided keeps the file. Real continuation
claims and execution leases run over the output lifecycle harness, with storage doubled.

The run holding its lease counts as working on its files only because the run, or the
scheduler once the run is free, makes their attempts. The scheduler leaves every file of a run
that needs the person's sign-in to that run, so such a run makes the attempt at each of its
files that is due, not only at one whose results name an external source; the real resumer
checks that here, with the render-resume harness.
"""

import importlib
import os
import sys
from datetime import timedelta

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_output_lifecycle import lifecycle, production_modules  # noqa: E402,F401 (fixtures)
from test_orchestration_output_parent_claim import parent_claims  # noqa: E402,F401 (fixture)
from test_orchestration_render_resume import pending_result, resumption  # noqa: E402,F401 (fixture)
from functions_orchestration_output_store import parse_time  # noqa: E402
import functions_orchestration_output_wait as output_wait  # noqa: E402
from functions_orchestration_rendering import resume_render_file  # noqa: E402


# The output store's lease in the application: a 240-second wait limit, as in run 16.
APPLICATION_LEASE_SECONDS = 120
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


def _claim_run(parent_claims):
    """The run's execution lease, held through a real continuation claim.

    Its heartbeat thread is stopped: the test moves the clock itself and renews the lease by
    hand, as the heartbeat does every 10 seconds.
    """
    lease = parent_claims.claim()
    lease.stopped.set()
    lease.thread.join(timeout=5)
    return lease


def _busy(world, lease, seconds):
    """The run works on another step for ``seconds``, renewing its lease every 10 seconds."""
    for _ in range(seconds // 10):
        world.now += timedelta(seconds=10)
        lease.renew()


def _run(world):
    return world.runs.read_item("run-1", "conversation-1")


def test_a_file_whose_run_holds_its_lease_is_not_failed_past_the_limit(parent_claims, monkeypatch):
    print("Testing a file whose run is busy in another step...")
    logs, _telemetry = _wait_records(monkeypatch)
    world = parent_claims.world
    world.service.store.lease_seconds = APPLICATION_LEASE_SECONDS
    assert output_wait.output_wait_limit_seconds(APPLICATION_LEASE_SECONDS) == 240
    run_lease = _claim_run(parent_claims)
    # The run makes the file, then goes on with a parallel step's answer check.
    output = world.prepare()
    output_id = output["output_id"]
    made = world.raw(output)
    assert made["state"] == "waiting" and made["lease"] is None
    _busy(world, run_lease, 250)
    # 259 seconds after the file was made: the page read that failed it in run 16.
    world.now += timedelta(seconds=9)
    record, run = world.raw(output), _run(world)
    # By its own record the file is past the limit; its run holds it.
    assert output_wait.file_wait_limit_reached(record, world.now, lease_seconds=APPLICATION_LEASE_SECONDS)
    assert output_wait.run_lease_live(run, world.now) is True
    assert output_wait.output_due_since(record, world.now, run=run) is None
    assert not output_wait.output_wait_limit_reached(
        record, world.now, run=run, lease_seconds=APPLICATION_LEASE_SECONDS,
    )
    # Neither read path fails it: one file read, and the run list the page polls.
    assert world.service.read(output_id)["state"] == "waiting"
    assert [listed["state"] for listed in world.service.list_public_outputs("run-1")] == ["waiting"]
    # However long the run stays busy, renewing its lease.
    _busy(world, run_lease, 600)
    assert world.service.read(output_id)["state"] == "waiting"
    assert world.raw(output)["updated_at"] == made["updated_at"]
    assert logs == []
    print("Test passed!")


@pytest.mark.parametrize("ending", ["released", "expired"])
def test_once_the_run_lease_ends_and_nothing_claims_the_file_it_fails(parent_claims, monkeypatch, ending):
    print(f"Testing a file whose run's lease was {ending}...")
    logs, telemetry = _wait_records(monkeypatch)
    world = parent_claims.world
    world.service.store.lease_seconds = APPLICATION_LEASE_SECONDS
    run_lease = _claim_run(parent_claims)
    output = world.prepare()
    output_id = output["output_id"]
    made = parse_time(world.raw(output)["created_at"])
    _busy(world, run_lease, 300)
    if ending == "released":
        # The run paused: its lease is released, which writes the run.
        run_lease.close(release=True)
        ended = world.now
        assert _run(world)["execution_lease"] is None
    else:
        # The run's worker was lost: its lease runs out 45 seconds after its last heartbeat, and
        # nothing succeeds it.
        ended = parse_time(_run(world)["execution_lease"]["expires_at"])
        assert ended == world.now + timedelta(seconds=45)
    # The wait is measured from the end of the run's lease, not from when the file was made.
    world.now = ended + timedelta(seconds=240)
    assert world.service.read(output_id)["state"] == "waiting"
    assert logs == []
    world.now = ended + timedelta(seconds=241)
    failed = world.service.read(output_id)
    assert failed["state"] == "failed" and failed["error_code"] == "output_wait_limit"
    assert failed["can_retry"] is False
    # Read again: failed once, recorded once.
    assert world.service.read(output_id)["error_code"] == "output_wait_limit"
    ((message, kwargs),) = logs
    assert message == "[ORCHESTRATION_OUTPUT] A file nothing worked on reached its wait limit."
    extra = kwargs["extra"]
    assert {key: extra[key] for key in (
        "output_state", "claim_holder", "lease_live", "run_lease_live", "run_lease_ended_seconds",
        "due_seconds", "waited_seconds", "wait_limit_seconds",
    )} == {
        "output_state": "waiting", "claim_holder": "none", "lease_live": False,
        "run_lease_live": False, "run_lease_ended_seconds": 241, "due_seconds": 241,
        "waited_seconds": int((world.now - made).total_seconds()), "wait_limit_seconds": 240,
    }
    # The run's part reaches telemetry as its values.
    properties = telemetry._build_logger_extra(message, extra)
    assert properties["sc_run_lease_live"] is False and properties["sc_run_lease_ended_seconds"] == 241
    print("Test passed!")


def test_a_live_claim_on_the_file_still_counts(parent_claims, monkeypatch):
    print("Testing a file whose attempt holds a live claim...")
    logs, _telemetry = _wait_records(monkeypatch)
    world = parent_claims.world
    store = world.service.store
    store.lease_seconds = APPLICATION_LEASE_SECONDS
    # The run holds no lease: the file's own claim is what holds it.
    output = world.prepare()
    output_id = output["output_id"]
    claim = store.claim_due(output_id, worker_id="render-worker")
    assert claim is not None
    for _renewal in range(5):
        world.now += timedelta(seconds=60)
        assert world.service.read(output_id)["state"] == "rendering"
        store.renew(claim)
    # Claimed for 300 seconds, past the limit: working, however long it takes.
    record = world.raw(output)
    assert output_wait.output_due_since(record, world.now, run=_run(world)) is None
    # The worker is lost: its lease ends, and nothing claims the file for the whole limit.
    ended = parse_time(record["lease"]["expires_at"])
    world.now = ended + timedelta(seconds=240)
    assert world.service.read(output_id)["state"] == "rendering"
    world.now = ended + timedelta(seconds=241)
    assert world.service.read(output_id)["error_code"] == "output_wait_limit"
    ((_message, kwargs),) = logs
    assert kwargs["extra"]["claim_holder"] == "worker_claim"
    assert kwargs["extra"]["due_seconds"] == 241
    print("Test passed!")


def test_a_run_claim_made_while_the_failure_is_written_keeps_the_file(parent_claims, monkeypatch):
    print("Testing a run claimed between the read's decision and its write...")
    logs, _telemetry = _wait_records(monkeypatch)
    world = parent_claims.world
    store = world.service.store
    store.lease_seconds = APPLICATION_LEASE_SECONDS
    output = world.prepare()
    output_id = output["output_id"]
    # Nothing has held the file or its run for longer than the limit.
    world.now += timedelta(seconds=241)
    written = store._batch
    claims = []

    def claim_meanwhile(run, record, **kwargs):
        if not claims:
            # The scheduler claims the run for its files after the write read the run.
            claims.append(_claim_run(parent_claims))
        return written(run, record, **kwargs)

    monkeypatch.setattr(store, "_batch", claim_meanwhile)
    # The write is conditional on the run as it read it: it is refused, read again, and the
    # live claim keeps the file.
    assert world.service.read(output_id)["state"] == "waiting"
    assert len(claims) == 1 and world.raw(output)["state"] == "waiting"
    assert output_wait.run_lease_live(_run(world), world.now) is True
    assert logs == []
    # That claim ends without claiming the file: the clock runs from its release.
    claims[0].close(release=True)
    released = world.now
    world.now = released + timedelta(seconds=240)
    assert world.service.read(output_id)["state"] == "waiting"
    world.now = released + timedelta(seconds=241)
    assert world.service.read(output_id)["error_code"] == "output_wait_limit"
    ((_message, kwargs),) = logs
    assert kwargs["extra"]["run_lease_ended_seconds"] == kwargs["extra"]["due_seconds"] == 241
    print("Test passed!")


def test_the_wait_started_record_says_the_run_holds_its_lease(parent_claims):
    print("Testing the record of a wait that starts while its run works...")
    world = parent_claims.world
    world.service.store.lease_seconds = APPLICATION_LEASE_SECONDS
    _claim_run(parent_claims)
    output = world.prepare()
    facts = output_wait.read_output_wait_facts(world.service, output["output_id"])
    assert {key: facts[key] for key in (
        "output_state", "claim_holder", "run_lease_live", "run_lease_ended_seconds", "due_seconds",
    )} == {
        "output_state": "waiting", "claim_holder": "none", "run_lease_live": True,
        "run_lease_ended_seconds": None, "due_seconds": None,
    }
    print("Test passed!")


def test_the_run_part_of_the_rule():
    print("Testing the run's part of the wait rule...")
    now = parse_time("2030-01-01T00:10:00+00:00")
    # The file's own record: last written at 00:02, due 480 seconds by itself.
    record = {"state": "waiting", "lease": None, "updated_at": "2030-01-01T00:02:00+00:00"}
    file_due = parse_time(record["updated_at"])

    def run_with(lease, updated_at="2030-01-01T00:01:00+00:00"):
        return {"execution_lease": lease, "updated_at": updated_at}

    live = run_with({"token": "run", "claim_id": "claim", "expires_at": "2030-01-01T00:10:30+00:00"})
    expired_late = run_with({"token": "run", "expires_at": "2030-01-01T00:07:00+00:00"})
    expired_early = run_with({"token": "run", "expires_at": "2030-01-01T00:01:30+00:00"})
    released_late = run_with(None, "2030-01-01T00:08:00+00:00")
    released_early = run_with(None, "2030-01-01T00:00:30+00:00")
    # A lease whose expiry cannot be read is taken as live; one without a token is no lease.
    unreadable = run_with({"token": "run", "expires_at": "soon"})
    tokenless = run_with({})

    assert [output_wait.run_lease_live(run, now) for run in (
        live, expired_late, released_late, unreadable, tokenless, None,
    )] == [True, False, False, True, False, None]
    assert [output_wait.run_lease_ended_at(run, now) for run in (
        live, expired_late, released_late, unreadable, tokenless, None,
    )] == [
        None, parse_time("2030-01-01T00:07:00+00:00"), parse_time("2030-01-01T00:08:00+00:00"),
        None, parse_time("2030-01-01T00:01:00+00:00"), None,
    ]
    # Held while the run's lease is live, and not decided while the run is unknown.
    for run in (live, unreadable, None):
        assert output_wait.output_due_since(record, now, run=run) is None
    # Otherwise due from the later of the file's own moment and the end of the run's last lease.
    assert output_wait.output_due_since(record, now, run=expired_late) == parse_time("2030-01-01T00:07:00+00:00")
    assert output_wait.output_due_since(record, now, run=released_late) == parse_time("2030-01-01T00:08:00+00:00")
    for run in (expired_early, released_early, tokenless):
        assert output_wait.output_due_since(record, now, run=run) == file_due
    # A live claim on the file holds it, whatever its run.
    claimed = {**record, "lease": {"token": "file", "expires_at": "2030-01-01T00:11:00+00:00"}}
    for run in (live, expired_late, released_early, tokenless):
        assert output_wait.output_due_since(claimed, now, run=run) is None
    # The 240-second limit of 120-second leases.
    assert output_wait.file_wait_limit_reached(record, now, lease_seconds=120) is True
    assert [output_wait.output_wait_limit_reached(record, now, run=run, lease_seconds=120) for run in (
        live, expired_late, released_late, released_early,
    )] == [False, False, False, True]
    # A run never makes a wait longer than the file's own, so the file's check is a necessary
    # condition: its run is read only for a file past the limit by its own record.
    records = [
        record, claimed, {**record, "updated_at": "2030-01-01T00:09:00+00:00"},
        {**record, "state": "retry_scheduled", "next_retry_at": "2030-01-01T00:04:00+00:00"},
        {**record, "state": "rendering", "lease": {"token": "file", "expires_at": "2030-01-01T00:03:00+00:00"}},
    ]
    runs = [live, expired_late, expired_early, released_late, released_early, unreadable, tokenless, None]
    for candidate in records:
        for run in runs:
            for lease_seconds in (30, 60, 120, 240):
                if output_wait.output_wait_limit_reached(candidate, now, run=run, lease_seconds=lease_seconds):
                    assert output_wait.file_wait_limit_reached(candidate, now, lease_seconds=lease_seconds)
    print("Test passed!")


def _continue_run(case, output, observed):
    """The run's continuation resuming its waiting file step, as the executor resumes it."""
    return resume_render_file(
        case.step, case.context, pending_result(case, output),
        service_factory=case.service_factory, resolve_inputs=case.resolve_inputs,
        build_step_result=case.world.modules.schema.build_step_result,
        build_failure=case.world.modules.schema.build_failure, settings={}, user_id=case.user_id,
        cancel_requested=case.cancel_requested, observe_render=observed.append, continue_attempt=True,
    )


@pytest.mark.parametrize("requires_session", [True, False])
def test_a_run_that_needs_the_sign_in_tries_each_of_its_files_again(resumption, requires_session):
    print(f"Testing who tries a file again when the run needs the sign-in: {requires_session}...")
    case, world = resumption, resumption.world
    output = world.prepare()
    world.failures["json"] = [TimeoutError("The first render was interrupted.")]
    output = world.run(output)
    world.advance_due(output)
    assert world.raw(output)["state"] == "retry_scheduled"
    # The file's results name no action, web or agent.
    reader = case.resolve_inputs.return_value["source"]
    assert world.service.results.lineage_names_external_source([reader.reference]) is False
    run = _run(world)
    run["continuation_requires_session"] = requires_session
    world.runs.upsert_item(run)
    calls = len(world.render_calls)
    observed = []
    result = _continue_run(case, output, observed)
    if requires_session:
        # The scheduler leaves every file of this run to it (``session_required``), so the run
        # makes the attempt that is due.
        assert result["status"] == "completed" and world.raw(output)["state"] == "completed"
        assert len(world.render_calls) == calls + 1 and len(observed) == 1
    else:
        # The scheduler makes this file's attempts: the run only reads it.
        assert result["status"] == "waiting" and world.raw(output)["state"] == "retry_scheduled"
        assert len(world.render_calls) == calls and observed == []
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
