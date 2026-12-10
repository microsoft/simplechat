#!/usr/bin/env python3
# test_orchestration_result_store_shared_checks.py
"""
Functional test for a result store's checks of its attempt within one bounded read.
Version: 1.0.168
Implemented in: 1.0.168

This test ensures that a result store bound to an attempt reads the attempt's run and
conversation once within a bounded read of results (a single check, or a read operation), that
a check before a write, another thread and an independent context read now, that a read
operation checks the attempt live again before it returns, and that a conversation or run
revoked mid-turn is refused by the next check of a result.
"""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context, copy_context

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from functions_orchestration_results import ResultUnavailableError  # noqa: E402
from functions_workflow_result_store import (  # noqa: E402
    AnalysisWorkUnitConflictError, _orchestration_identity, _orchestration_scope,
)
from test_orchestration_result_read_amplification import citation_graph  # noqa: E402

REFUSED = (ResultUnavailableError, AnalysisWorkUnitConflictError)


def revoke(graph, change):
    """A change to the conversation or the attempt's run that ends its access to a result."""
    if change == "conversation":
        graph.fixture.conversation["orchestration_deleted"] = True
    elif change == "owner":
        graph.run["user_id"] = "foreign-owner"
    elif change == "attempt":
        graph.run["attempt_index"] = graph.reference.producer.attempt_index + 1
    elif change == "checkpoint":
        graph.run["checkpoints_deleted"] = True
    elif change == "disabled":
        for step in graph.run["plan"]["steps"]:
            step["enabled"] = False
    # The attempt's own state, which only the store's check of the attempt reads.
    elif change == "claim":
        graph.run["execution_lease"]["claim_id"] = "replacement-claim"
    elif change == "superseded":
        graph.run["latest_attempt_run_id"] = "run-2"


def scope():
    return _orchestration_scope("owner", "conversation-1", "run-1")


def test_a_single_check_of_a_result_reads_its_attempt_once(monkeypatch):
    """Within one check of a result, every check of the attempt shares one read made now."""
    graph = citation_graph(monkeypatch, blob=False)
    reader = graph.fixture.service.open_result(graph.reference)
    graph.counts.clear()
    reader.recheck()
    assert graph.counts["lease"] == 1
    # The next check of the same result reads the attempt again, now.
    reader.recheck()
    assert graph.counts["lease"] == 2


@pytest.mark.parametrize("change", [
    "conversation", "owner", "attempt", "checkpoint", "disabled", "claim", "superseded",
])
def test_a_revocation_mid_turn_is_refused_by_the_next_check_of_a_result(monkeypatch, change):
    graph = citation_graph(monkeypatch, blob=False)
    service = graph.fixture.service
    reader = service.open_result(graph.reference)
    assert reader.read_text() == "Draft answer."
    revoke(graph, change)
    with pytest.raises(REFUSED):
        reader.recheck()
    with pytest.raises(REFUSED):
        service.open_result(graph.reference)
    with pytest.raises(REFUSED):
        with service.read_operation():
            service.open_result(graph.reference)


@pytest.mark.parametrize("change", ["claim", "superseded"])
def test_a_read_operation_checks_its_attempt_live_before_it_returns(monkeypatch, change):
    """The attempt's state is read once inside a read operation, and again, now, at its end.

    A claim replaced or a run superseded while the bounded read is under way is not seen by its
    later reads, which share the first read of the attempt, and is refused before the bounded
    read returns.
    """
    graph = citation_graph(monkeypatch, blob=False)
    service = graph.fixture.service
    with pytest.raises(AnalysisWorkUnitConflictError):
        with service.read_operation():
            reader = service.open_result(graph.reference)
            assert reader.read_text() == "Draft answer."
            revoke(graph, change)
            assert reader.read_text() == "Draft answer."
    assert service._read_operation.get() is None
    assert service.access._read_operation.get() is None


def test_a_check_before_a_write_reads_its_attempt_now_within_a_bounded_read(monkeypatch):
    graph = citation_graph(monkeypatch, blob=False)
    service = graph.fixture.service
    graph.run["status"] = "running"
    step_id = graph.run["plan"]["steps"][0]["step_id"]
    identity = _orchestration_identity("owner", "conversation-1", "run-1", step_id)
    with service.single_check():
        service.store._check_orchestration_execution(scope())
        graph.counts.clear()
        service.store._check_orchestration_execution(scope())
        assert graph.counts["lease"] == 0
        service.store._check_orchestration_execution(identity, writable=True)
        service.store._check_orchestration_execution(identity, writable=True)
        assert graph.counts["lease"] == 2


def test_another_thread_or_context_reads_its_attempt_now(monkeypatch):
    graph = citation_graph(monkeypatch, blob=False)
    service = graph.fixture.service
    check = service.store._check_orchestration_execution
    with service.single_check():
        check(scope())
        context = copy_context()
        graph.counts.clear()
        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(context.run, check, scope()).result()
        assert graph.counts["lease"] == 1
        Context().run(check, scope())
        assert graph.counts["lease"] == 2
    # A context copied inside the bounded read keeps nothing once it has ended.
    graph.run["execution_lease"]["claim_id"] = "replacement-claim"
    with pytest.raises(AnalysisWorkUnitConflictError):
        context.run(check, scope())


def test_one_bounded_read_inside_another_shares_nothing_with_it(monkeypatch):
    """Each bounded read keeps its own reads: one entered inside another reads the attempt now."""
    graph = citation_graph(monkeypatch, blob=False)
    first = graph.fixture.service
    second = type(first)(first.store, first.access)
    with first.single_check():
        first.store._check_orchestration_execution(scope())
        graph.counts.clear()
        with second.single_check():
            second.store._check_orchestration_execution(scope())
            second.store._check_orchestration_execution(scope())
        assert graph.counts["lease"] == 1
        first.store._check_orchestration_execution(scope())
        assert graph.counts["lease"] == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
