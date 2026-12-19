#!/usr/bin/env python3
# test_orchestration_handover_confirmations.py
"""
Functional test for confirmations of an attempt's run and conversation.
Version: 1.0.165
Implemented in: 1.0.165

This test ensures that a check of an attempt's lease that only reads accepts a confirmation of
the attempt's run and conversation made less than CONFIRMATION_SECONDS ago, and that every other
check reads now: a check before a write (each attempt at a checkpoint write included), a check
after the interval, a check after a failed read. A cancellation, a deletion or an expired lease
is still seen, the lease's expiry is checked against the clock each time, and a write refreshes
what the attempt confirmed. A retained result's checks keep their own rule and read now. In runs
20 and 21 each lease check read the conversation and the run again, hundreds of times a step.
"""

import importlib
import os
import sys
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
from azure.core import MatchConditions
from azure.cosmos import exceptions

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)
from test_support.orchestration_harness_execution import HarnessEnvironment  # noqa: E402


class _Clock:
    def __init__(self):
        self.value = 1000.0

    def monotonic(self):
        return self.value


@pytest.fixture
def leased(modules, monkeypatch):
    """A claimed attempt with its lease, counting reads of its conversation and run."""
    harness = HarnessEnvironment(monkeypatch)
    harness.create(replies=["Prepared."])
    record, lease = harness.claim()
    recovery = harness.recovery
    clock = _Clock()
    monkeypatch.setattr(recovery, "time", SimpleNamespace(monotonic=clock.monotonic))
    reads = {"conversations": 0, "runs": 0}
    for name, container in (("conversations", harness.conversations), ("runs", harness.runs)):
        original = container.read_item

        def counted(*args, __original=original, __name=name, **kwargs):
            reads[__name] += 1
            return __original(*args, **kwargs)
        monkeypatch.setattr(container, "read_item", counted)
    yield SimpleNamespace(harness=harness, record=record, lease=lease, recovery=recovery, clock=clock, reads=reads)
    lease.close()


def _replace(container, item, partition, **updates):
    previous = container.read_item(item, partition)
    replacement = deepcopy(previous)
    replacement.update(updates)
    return container.replace_item(
        item=item, body=replacement, etag=previous["_etag"], match_condition=MatchConditions.IfNotModified,
    )


def test_checks_that_only_read_use_the_confirmation_of_the_last_second(leased):
    lease, reads, seconds = leased.lease, leased.reads, leased.recovery.CONFIRMATION_SECONDS
    first = lease.confirmed()
    assert reads == {"conversations": 1, "runs": 1}
    for _ in range(50):
        assert lease.confirmed() is first
        assert lease.authorized()["id"] == "conversation-1"
        assert lease.cancel_requested() is False
    assert reads == {"conversations": 1, "runs": 1}
    leased.clock.value += seconds
    lease.confirmed()
    assert reads == {"conversations": 2, "runs": 2}


def test_a_check_before_a_write_reads_now(leased):
    lease, reads = leased.lease, leased.reads
    lease.confirmed()
    lease.read()
    lease.read()
    assert reads == {"conversations": 3, "runs": 3}


def test_a_cancellation_is_seen_once_the_interval_ends_and_at_once_by_a_read(leased):
    lease, harness = leased.lease, leased.harness
    assert lease.cancel_requested() is False
    _replace(harness.runs, "run-1", "conversation-1", cancellation_requested_at="2026-12-09T12:00:00+00:00")
    assert lease.read().get("cancellation_requested_at")
    leased.clock.value += leased.recovery.CONFIRMATION_SECONDS
    assert lease.cancel_requested() is True


def test_a_failed_read_is_never_kept(leased):
    lease, harness, recovery = leased.lease, leased.harness, leased.recovery
    lease.confirmed()
    conversation = harness.conversations.read_item("conversation-1", "conversation-1")
    _replace(harness.conversations, "conversation-1", "conversation-1", user_id="someone-else")
    leased.clock.value += recovery.CONFIRMATION_SECONDS
    with pytest.raises(Exception):
        lease.confirmed()
    _replace(harness.conversations, "conversation-1", "conversation-1", user_id=conversation["user_id"])
    # Still inside the interval of the failed read: nothing was kept, so this reads again.
    assert lease.confirmed()["id"] == "run-1"


def test_another_owner_is_seen_once_the_interval_ends(leased):
    lease, harness, recovery = leased.lease, leased.harness, leased.recovery
    lease.confirmed()
    current = harness.runs.read_item("run-1", "conversation-1")
    _replace(
        harness.runs, "run-1", "conversation-1",
        execution_lease={**current["execution_lease"], "token": "another-owner"},
    )
    with pytest.raises(recovery.CheckpointError):
        lease.read()
    leased.clock.value += recovery.CONFIRMATION_SECONDS
    with pytest.raises(recovery.CheckpointError):
        lease.confirmed()


def test_the_lease_expiry_is_checked_against_the_clock_each_time(leased, monkeypatch):
    lease, recovery = leased.lease, leased.recovery
    confirmed = lease.confirmed()
    expires_at = recovery.datetime.fromisoformat(confirmed["execution_lease"]["expires_at"])
    monkeypatch.setattr(recovery, "_now", lambda: expires_at + timedelta(seconds=1))
    monkeypatch.setattr(importlib.import_module("functions_orchestration_leases"), "_now", lambda: expires_at + timedelta(seconds=1))
    with pytest.raises(recovery.CheckpointError):
        lease.confirmed()
    assert leased.reads == {"conversations": 1, "runs": 1}


def test_a_write_refreshes_what_the_attempt_confirmed(leased):
    lease, reads = leased.lease, leased.reads
    lease.confirmed()
    saved = lease.update({"finalization_status": "pending"})
    before = dict(reads)
    confirmed = lease.confirmed()
    assert reads == before
    assert confirmed["finalization_status"] == "pending" and confirmed["_etag"] == saved["_etag"]


def test_a_checkpoint_write_reads_now_and_a_checkpoint_read_accepts_the_confirmation(leased):
    lease, reads, recovery = leased.lease, leased.reads, leased.recovery
    store = recovery.checkpoint_store(
        leased.record, lease.confirmed, token=lease.token, claim_id=lease.claim_id,
        authorize_write=lease.read,
    )
    lease.confirmed()
    store.has_manifest("prepare")
    store.has_manifest("prepare")
    assert reads == {"conversations": 1, "runs": 1}
    store.initialize()
    assert reads == {"conversations": 2, "runs": 2}


def test_a_confirmation_reads_once_an_interval_and_keeps_no_failure(modules, monkeypatch):
    confirmation_module = importlib.import_module("functions_orchestration_confirmation")
    clock = _Clock()
    monkeypatch.setattr(confirmation_module, "time", SimpleNamespace(monotonic=clock.monotonic))
    calls, failing = [], [False]

    def read():
        calls.append(clock.value)
        if failing[0]:
            raise PermissionError("No longer available.")
        return {"id": "conversation-1"}

    confirmed = confirmation_module.Confirmation(read)
    assert confirmed() is confirmed()
    assert len(calls) == 1
    clock.value += confirmation_module.CONFIRMATION_SECONDS
    failing[0] = True
    with pytest.raises(PermissionError):
        confirmed()
    with pytest.raises(PermissionError):
        confirmed()
    failing[0] = False
    assert confirmed() == {"id": "conversation-1"}
    assert len(calls) == 4
    assert confirmed.now() == {"id": "conversation-1"} and len(calls) == 5


def test_a_check_before_a_write_reads_now_through_a_confirmation(modules, monkeypatch):
    confirmation_module = importlib.import_module("functions_orchestration_confirmation")
    clock = _Clock()
    monkeypatch.setattr(confirmation_module, "time", SimpleNamespace(monotonic=clock.monotonic))
    calls = []
    confirmed = confirmation_module.Confirmation(lambda: calls.append(1) or {"id": "conversation-1"})
    confirmed()
    confirmed()
    assert len(calls) == 1
    assert confirmation_module.read_now(confirmed)() == {"id": "conversation-1"}
    assert len(calls) == 2

    def plain():
        return True
    assert confirmation_module.read_now(plain) is plain


def test_every_attempt_at_a_checkpoint_write_reads_now(leased, monkeypatch):
    lease, harness, recovery = leased.lease, leased.harness, leased.recovery
    store = recovery.checkpoint_store(
        leased.record, lease.confirmed, token=lease.token, claim_id=lease.claim_id,
        authorize_write=lease.read,
    )
    store.initialize()
    original = store.container.execute_item_batch
    attempts = []

    def conflicted(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            # Another writer moved the lifecycle, and the conversation was lost meanwhile:
            # the lifecycle's etag says nothing of the conversation.
            _replace(harness.conversations, "conversation-1", "conversation-1", user_id="someone-else")
            raise exceptions.CosmosHttpResponseError(status_code=412, message="Precondition failed.")
        return original(*args, **kwargs)

    monkeypatch.setattr(store.container, "execute_item_batch", conflicted)
    with pytest.raises(Exception):
        store.save_step({"step_id": "prepare", "status": "running"})
    # The retry was checked on a read made now, which refused it: no second batch was sent,
    # although the attempt had confirmed its conversation within the last second. The refused
    # read dropped that confirmation, so the next check reads and refuses too.
    assert attempts == [1]
    with pytest.raises(Exception):
        lease.confirmed()


def test_a_retained_result_check_reads_now_each_time(modules):
    results = importlib.import_module("functions_orchestration_results")
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    conversation = {"id": "conversation-1", "user_id": "owner"}
    run = {
        "id": "run-1", "user_id": "owner", "conversation_id": "conversation-1", "attempt_index": 1,
        "status": "running", "plan": {"steps": [{"step_id": "step-1", "capability_id": "compose"}]},
    }
    reads = []
    access = results.OrchestrationResultAccess(
        user_id="owner", conversation_id="conversation-1",
        read_conversation=lambda cid: reads.append("conversation") or dict(conversation),
        read_run=lambda rid: reads.append("run") or dict(run),
    )
    producer = contracts.ProducerIdentity(
        user_id="owner", conversation_id="conversation-1", run_id="run-1", attempt_index=1,
        step_id="step-1", capability_id="compose", contract_version="v1",
    )
    # A retained result's checks keep their own rule: outside one bounded read each check
    # reads the conversation and the producer's run now, and a loss is refused at once.
    access.authorize_producer(producer)
    access.authorize_producer(producer)
    assert reads == ["conversation", "run", "conversation", "run"]
    conversation["orchestration_deleted"] = True
    with pytest.raises(results.ResultUnavailableError):
        access.authorize_producer(producer)


def test_a_continuation_lease_never_keeps_a_record_its_own_rule_refuses(leased):
    harness, record, lease = leased.harness, leased.record, leased.lease
    continuation = importlib.import_module("functions_orchestration_continuation")
    own = continuation.ContinuationExecutionLease(
        deepcopy(record), lease.authorize, message_container=harness.messages,
    )
    own.confirmed()
    # Another claim of the same attempt: the base rule (token, claim, expiry) still holds,
    # but the continuation's own rule refuses the changed claim.
    _replace(harness.runs, "run-1", "conversation-1", continuation_submission={"claim_id": "another-claim"})
    with pytest.raises(leased.recovery.CheckpointError):
        own.read()
    with pytest.raises(leased.recovery.CheckpointError):
        own.confirmed()
