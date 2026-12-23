#!/usr/bin/env python3
# test_orchestration_result_open_reads.py
"""
Functional test for the reads made when an Orchestrate attempt opens a retained result.
Version: 1.0.166
Implemented in: 1.0.166

This test ensures that opening a committed result again does not reread the records that
cannot change. Its commit row, receipt, manifest record and descriptor are created once and
removed only after the result's guard is tombstoned, so a store that verified them answers a
later open from what it verified, after reading the guard now; that read also checks the bound
execution now. Every check of a result is still made now: a deleted, revoked, disabled or
reclaimed result is refused at its next open, by any store, and every write path reads the
guard now. Before, each open read the guard about three times and the commit row, the
manifest record and the descriptor again: an attempt opens the same few results about a
hundred times.
"""

import importlib
import os
import sys
from copy import deepcopy
from types import SimpleNamespace

import pytest
from azure.core import MatchConditions

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.orchestration_results import ResultFixture  # noqa: E402

store_module = importlib.import_module("functions_workflow_result_store")
results_module = importlib.import_module("functions_orchestration_results")

TOKEN = "server-attempt-token"


def _identity():
    return store_module._orchestration_identity("owner", "conversation-1", "run-1", "analyze")


def _kind(item_id):
    """The record a result item read touched: guard, final row, manifest record or chunk."""
    if item_id.startswith("analysis-work:"):
        return {"lifecycle": "guard", "final": "final"}.get(item_id.split(":")[3], "control")
    if item_id.endswith(":manifest"):
        return "manifest"
    return "chunk" if ":chunk:" in item_id else "other"


@pytest.fixture
def opened(monkeypatch):
    """A committed retained result, its service, and the reads made from here on."""
    fixture = ResultFixture(blob=True)
    task = fixture.save()
    reads, downloads = [], []
    original = fixture.container.read_item

    def counted(*args, **kwargs):
        item = kwargs.get("item", args[0] if args else None)
        reads.append((_kind(item), item))
        return original(*args, **kwargs)
    monkeypatch.setattr(fixture.container, "read_item", counted)
    get_blob_client = fixture.blobs.get_blob_client

    def counted_client(*args, **kwargs):
        client = get_blob_client(*args, **kwargs)
        download = client.download_blob

        def counted_download(*download_args, **download_kwargs):
            downloads.append(1)
            return download(*download_args, **download_kwargs)
        client.download_blob = counted_download
        return client
    monkeypatch.setattr(fixture.blobs, "get_blob_client", counted_client)
    reference = task.outputs[0]
    commit = original(
        item=store_module._analysis_control_id(
            _identity(), "final", f"{store_module.ORCHESTRATION_RESULT_COMMIT_KEY}:{reference.manifest_sha256}",
        ),
        partition_key="run-1",
    )
    return SimpleNamespace(
        fixture=fixture, service=fixture.service, store=fixture.service.store, task=task,
        reference=reference, reads=reads, downloads=downloads, original_read=original,
        descriptor_manifest=store_module._record_id(_identity(), commit["reference"], "manifest"),
    )


def _open_and_read(service, reference):
    reader = service.open_result(reference)
    reader.metadata()
    return list(reader.iter_items())


def _kinds(reads):
    return [kind for kind, _ in reads]


def _guard(opened):
    return opened.original_read(
        item=store_module._analysis_control_id(_identity(), "lifecycle"), partition_key="run-1",
    )


def _bound(opened, run):
    """The result service of an attempt whose store is bound to its execution."""
    bound = opened.store.for_orchestration_execution(
        "owner", "conversation-1", "run-1", guard_token=TOKEN, check_execution=lambda: deepcopy(run),
    )
    return bound, results_module.OrchestrationResults(bound, opened.service.access)


def _running_run():
    return {
        "id": "run-1", "run_id": "run-1", "user_id": "owner", "conversation_id": "conversation-1",
        "attempt_index": 1, "planner_contract_version": 2, "status": "running",
        "plan": {"planner_contract_version": 2, "steps": [{"step_id": "analyze", "enabled": True}]},
        "execution_lease": {"token": TOKEN, "claim_id": None},
    }


def test_a_later_open_reads_the_guard_now_and_not_the_records_that_cannot_change(opened):
    first = _open_and_read(opened.service, opened.reference)
    assert _kinds(opened.reads).count("final") == 1
    assert (("manifest", opened.descriptor_manifest)) in opened.reads
    first_reads, first_downloads = len(opened.reads), len(opened.downloads)
    second = _open_and_read(opened.service, opened.reference)
    sections = len(opened.downloads) - first_downloads
    # The first open also downloaded the descriptor; a later open downloads the sections only.
    assert second == first and sections >= 1 and first_downloads == sections + 1
    per_open = len(opened.reads) - first_reads
    for _ in range(40):
        before = len(opened.reads)
        assert _open_and_read(opened.service, opened.reference) == first
        later = opened.reads[before:]
        # Every open still reads the guard now; none reads the commit row or the descriptor's
        # manifest record again, and the data sections are read each time.
        assert "guard" in _kinds(later)
        assert "final" not in _kinds(later)
        assert ("manifest", opened.descriptor_manifest) not in later
        assert len(later) == per_open
    assert len(opened.downloads) == first_downloads + 41 * sections


def test_every_open_checks_the_bound_execution_now(opened):
    run = _running_run()
    checks = []
    bound = opened.store.for_orchestration_execution(
        "owner", "conversation-1", "run-1", guard_token=TOKEN,
        check_execution=lambda: checks.append(1) or deepcopy(run),
    )
    service = results_module.OrchestrationResults(bound, opened.service.access)
    service.open_result(opened.reference).metadata()
    for _ in range(5):
        before = len(checks)
        service.open_result(opened.reference).metadata()
        assert len(checks) > before


def test_a_new_store_reads_its_records_again(opened):
    _open_and_read(opened.service, opened.reference)
    reads = len(opened.reads)
    restarted = opened.fixture.restart()
    _open_and_read(restarted, opened.reference)
    later = _kinds(opened.reads[reads:])
    assert "final" in later and "guard" in later
    assert ("manifest", opened.descriptor_manifest) in opened.reads[reads:]


@pytest.mark.parametrize("deleting", ["another store", "the same store"])
def test_a_deleted_result_is_refused_at_its_next_open(opened, deleting):
    _open_and_read(opened.service, opened.reference)
    store = opened.fixture.restart().store if deleting == "another store" else opened.store
    store.delete_orchestration_results("owner", "conversation-1", "run-1")
    assert _guard(opened)["deleted"] is True
    with pytest.raises(store_module.AnalysisWorkUnitConflictError) as refused:
        opened.service.open_result(opened.reference)
    assert refused.value.code == "analysis_work_deleted"


def test_a_fenced_result_is_refused_as_a_first_open_refuses_it(opened):
    _open_and_read(opened.service, opened.reference)
    opened.fixture.restart().store.fence_analysis_attempt(_identity())
    with pytest.raises(store_module.AnalysisWorkUnitConflictError) as remembered:
        opened.service.open_result(opened.reference)
    with pytest.raises(store_module.AnalysisWorkUnitConflictError) as first:
        opened.fixture.restart().open_result(opened.reference)
    assert remembered.value.code == first.value.code == "analysis_work_deleted"


def test_a_revoked_conversation_or_disabled_producer_is_refused_at_the_next_open(opened):
    _open_and_read(opened.service, opened.reference)
    opened.fixture.conversation["orchestration_deleted"] = True
    with pytest.raises(results_module.ResultUnavailableError):
        opened.service.open_result(opened.reference)
    opened.fixture.conversation.pop("orchestration_deleted")
    _open_and_read(opened.service, opened.reference)
    opened.fixture.runs["run-1"]["plan"]["steps"][0]["enabled"] = False
    with pytest.raises(results_module.ResultUnavailableError):
        opened.service.open_result(opened.reference)


def test_another_attempt_is_refused_at_the_next_open(opened):
    run = _running_run()
    bound, service = _bound(opened, run)
    _open_and_read(service, opened.reference)
    run["attempt_index"] = 2
    with pytest.raises((results_module.ResultUnavailableError, store_module.AnalysisWorkUnitConflictError)):
        service.open_result(opened.reference)


def test_a_guard_reclaimed_by_another_attempt_is_refused_at_the_next_open(opened):
    run = _running_run()
    bound, service = _bound(opened, run)
    _open_and_read(service, opened.reference)
    guard = _guard(opened)
    taken = {key: value for key, value in guard.items() if not key.startswith("_")}
    taken.update(token="another-attempt-token")
    opened.fixture.container.replace_item(
        item=guard["id"], body=taken, etag=guard["_etag"], match_condition=MatchConditions.IfNotModified,
    )
    with pytest.raises(store_module.AnalysisWorkUnitConflictError):
        service.open_result(opened.reference)
    with pytest.raises(store_module.AnalysisWorkUnitConflictError):
        bound.save_orchestration(
            "owner", "conversation-1", "run-1", "analyze", {"stale": True},
            guard_token=TOKEN, require_analysis_guard=True,
        )


def test_an_uncommitted_digest_is_read_again_each_time(opened):
    _open_and_read(opened.service, opened.reference)
    reads = len(opened.reads)
    for _ in range(3):
        with pytest.raises(store_module.WorkflowResultIntegrityError):
            opened.store.load_committed_orchestration_result(
                "owner", "conversation-1", "run-1", "analyze", "0" * 64,
            )
    # A commit not found is never kept, so a later commit is seen at once.
    assert _kinds(opened.reads[reads:]).count("final") == 3


def test_a_verified_open_is_a_copy(opened):
    sha = opened.reference.manifest_sha256
    first = opened.store.load_committed_orchestration_result("owner", "conversation-1", "run-1", "analyze", sha)
    first["changed"] = True
    again = opened.store.load_committed_orchestration_result("owner", "conversation-1", "run-1", "analyze", sha)
    assert "changed" not in again


def test_write_paths_read_the_guard_now_after_an_open(opened):
    _open_and_read(opened.service, opened.reference)
    for write in (
        lambda: opened.store.prepare_orchestration_result(
            "owner", "conversation-1", "run-1", "analyze", guard_token=TOKEN,
        ),
        lambda: opened.store.save_orchestration(
            "owner", "conversation-1", "run-1", "analyze", {"written": True},
            guard_token=TOKEN, require_analysis_guard=True,
        ),
        lambda: opened.store.cancel_analysis_attempt(_identity(), token=TOKEN),
        lambda: opened.store.fence_analysis_attempt(_identity()),
    ):
        reads = len(opened.reads)
        write()
        assert "guard" in _kinds(opened.reads[reads:])


def test_a_compare_and_swap_loop_replaces_the_guard_another_process_changed(opened):
    _open_and_read(opened.service, opened.reference)
    before = _guard(opened)["_etag"]
    opened.fixture.restart().store.save_orchestration(
        "owner", "conversation-1", "run-1", "analyze", {"other": True},
        guard_token=TOKEN, require_analysis_guard=True,
    )
    current = _guard(opened)["_etag"]
    assert current != before
    replaced = opened.fixture.container.replace_item
    attempts = []

    def counted_replace(*args, **kwargs):
        attempts.append(kwargs.get("etag"))
        return replaced(*args, **kwargs)
    opened.fixture.container.replace_item = counted_replace
    try:
        opened.store.cancel_analysis_attempt(_identity(), token=TOKEN)
    finally:
        opened.fixture.container.replace_item = replaced
    assert attempts == [current]
    assert _guard(opened)["stopped"] is True
    with pytest.raises(store_module.AnalysisWorkUnitConflictError):
        opened.store.save_orchestration(
            "owner", "conversation-1", "run-1", "analyze", {"after": True},
            guard_token=TOKEN, require_analysis_guard=True,
        )


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
