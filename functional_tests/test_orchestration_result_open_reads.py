#!/usr/bin/env python3
# test_orchestration_result_open_reads.py
"""
Functional test for the reads made when an Orchestrate attempt opens a retained result.
Version: 1.0.165
Implemented in: 1.0.165

This test ensures that opening a retained result reads each of its stored records by what can
change. Its analysis guard changes, so a check that only reads accepts the guard as read less
than CONFIRMATION_SECONDS ago, and every write path and compare-and-swap loop reads it now. Its
commit row, receipt, manifest record and descriptor are created once and removed only after the
guard is tombstoned, so one store reads each once. A deleted, revoked or reclaimed result is still
refused: at once by the process that changed it and by every write, and by the checks that only
read once the interval ends. In run 21 each open read the guard, the commit row and the manifest
again, and those reads were two thirds of what a hand-over still made after 1.0.163.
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
confirmation_module = importlib.import_module("functions_orchestration_confirmation")
results_module = importlib.import_module("functions_orchestration_results")
contracts = importlib.import_module("functions_orchestration_result_contracts")

class _Clock:
    def __init__(self):
        self.value = 1000.0

    def monotonic(self):
        return self.value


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
    clock = _Clock()
    monkeypatch.setattr(confirmation_module, "time", SimpleNamespace(monotonic=clock.monotonic))
    fixture = ResultFixture(blob=True)
    task = fixture.save()
    reads, downloads = [], []
    original = fixture.container.read_item

    def counted(*args, **kwargs):
        item = kwargs.get("item", args[0] if args else None)
        reads.append(_kind(item))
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
    return SimpleNamespace(
        fixture=fixture, service=fixture.service, store=fixture.service.store, task=task,
        reference=task.outputs[0], clock=clock, reads=reads, downloads=downloads,
    )


def _open_and_read(service, reference):
    reader = service.open_result(reference)
    reader.metadata()
    return list(reader.iter_items())


def _guard(container):
    return container.read_item(
        item=store_module._analysis_control_id(_identity(), "lifecycle"), partition_key="run-1",
    )


def _other_process(fixture):
    """Another instance: its own store over the same container, with nothing confirmed."""
    return fixture.restart().store


def test_opening_a_result_reads_its_guard_once_an_interval_and_its_commit_once(opened):
    first = _open_and_read(opened.service, opened.reference)
    after_first = list(opened.reads)
    assert after_first.count("final") == 1 and after_first.count("guard") == 1
    first_downloads = len(opened.downloads)
    assert _open_and_read(opened.service, opened.reference) == first
    sections = len(opened.downloads) - first_downloads
    # The first open also downloaded the descriptor; later opens read only the data sections.
    assert sections >= 1 and first_downloads == sections + 1
    for _ in range(40):
        assert _open_and_read(opened.service, opened.reference) == first
    # Forty more opens, each with a metadata check and a full read: no read of the guard, the
    # commit row or a manifest record, and no download of the descriptor. Only the data
    # sections are read again each time.
    assert opened.reads == after_first
    assert len(opened.downloads) == first_downloads + 41 * sections
    opened.clock.value += confirmation_module.CONFIRMATION_SECONDS
    _open_and_read(opened.service, opened.reference)
    assert opened.reads[len(after_first):] == ["guard"]


def test_a_new_store_reads_its_records_again(opened):
    _open_and_read(opened.service, opened.reference)
    reads = len(opened.reads)
    restarted = opened.fixture.restart()
    _open_and_read(restarted, opened.reference)
    assert "final" in opened.reads[reads:] and "manifest" in opened.reads[reads:]
    assert "guard" in opened.reads[reads:]


def test_a_result_deleted_by_another_process_is_refused_once_the_interval_ends(opened):
    _open_and_read(opened.service, opened.reference)
    _other_process(opened.fixture).delete_orchestration_results("owner", "conversation-1", "run-1")
    assert _guard(opened.fixture.container)["deleted"] is True
    # Within the interval a check that only reads accepts the guard it confirmed (the 1.0.163
    # rule); the result's bytes are gone, so only the open and its checks succeed.
    opened.service.open_result(opened.reference).metadata()
    opened.clock.value += confirmation_module.CONFIRMATION_SECONDS
    # The commit row, manifest record and descriptor are still remembered: the guard refuses.
    with pytest.raises(store_module.AnalysisWorkUnitConflictError) as refused:
        opened.service.open_result(opened.reference)
    assert refused.value.code == "analysis_work_deleted"


def test_a_result_fenced_in_the_same_process_is_refused_at_once(opened):
    _open_and_read(opened.service, opened.reference)
    opened.store.fence_analysis_attempt(_identity())
    with pytest.raises(store_module.AnalysisWorkUnitConflictError) as refused:
        opened.service.open_result(opened.reference)
    assert refused.value.code == "analysis_work_deleted"


def test_a_revoked_conversation_or_changed_producer_is_still_refused(opened):
    _open_and_read(opened.service, opened.reference)
    opened.fixture.conversation["orchestration_deleted"] = True
    opened.clock.value += confirmation_module.CONFIRMATION_SECONDS
    with pytest.raises(results_module.ResultUnavailableError):
        opened.service.open_result(opened.reference)
    opened.fixture.conversation.pop("orchestration_deleted")
    opened.clock.value += confirmation_module.CONFIRMATION_SECONDS
    _open_and_read(opened.service, opened.reference)
    opened.fixture.runs["run-1"]["plan"]["steps"][0]["enabled"] = False
    opened.clock.value += confirmation_module.CONFIRMATION_SECONDS
    with pytest.raises(results_module.ResultUnavailableError):
        opened.service.open_result(opened.reference)


def test_a_changed_or_uncommitted_digest_is_never_served_from_memory(opened):
    _open_and_read(opened.service, opened.reference)
    reads = len(opened.reads)
    for _ in range(3):
        with pytest.raises(store_module.WorkflowResultIntegrityError):
            opened.store.load_committed_orchestration_result(
                "owner", "conversation-1", "run-1", "analyze", "0" * 64,
            )
    # A commit not found is read again each time, so a later commit is seen at once.
    assert opened.reads[reads:].count("final") == 3


def test_write_paths_read_the_guard_now_after_an_open(opened):
    _open_and_read(opened.service, opened.reference)
    token = "server-attempt-token"
    for write in (
        lambda: opened.store.prepare_orchestration_result(
            "owner", "conversation-1", "run-1", "analyze", guard_token=token,
        ),
        lambda: opened.store.save_orchestration(
            "owner", "conversation-1", "run-1", "analyze", {"written": True},
            guard_token=token, require_analysis_guard=True,
        ),
        lambda: opened.store.cancel_analysis_attempt(_identity(), token=token),
        lambda: opened.store.fence_analysis_attempt(_identity()),
    ):
        reads = len(opened.reads)
        write()
        assert "guard" in opened.reads[reads:]


def test_a_compare_and_swap_loop_reads_the_guard_another_process_changed(opened):
    _open_and_read(opened.service, opened.reference)
    confirmed = opened.store._analysis_guard(_identity(), confirmed=True)
    other = _other_process(opened.fixture)
    # Another process writes the guard: its etag changes.
    other.save_orchestration(
        "owner", "conversation-1", "run-1", "analyze", {"other": True},
        guard_token="server-attempt-token", require_analysis_guard=True,
    )
    assert _guard(opened.fixture.container)["_etag"] != confirmed["_etag"]
    # The check that only reads still accepts its confirmation within the interval...
    assert opened.store._analysis_guard(_identity(), confirmed=True)["_etag"] == confirmed["_etag"]
    # ...but the cancel loop reads now and replaces the current guard on its first try.
    current_etag = _guard(opened.fixture.container)["_etag"]
    replaced = opened.fixture.container.replace_item
    attempts = []

    def counted_replace(*args, **kwargs):
        attempts.append(kwargs.get("etag"))
        return replaced(*args, **kwargs)
    opened.fixture.container.replace_item = counted_replace
    try:
        opened.store.cancel_analysis_attempt(_identity(), token="server-attempt-token")
    finally:
        opened.fixture.container.replace_item = replaced
    assert attempts == [current_etag]
    stopped = _guard(opened.fixture.container)
    assert stopped["stopped"] is True and stopped["stop_reason"] == "cancelled"
    # The write dropped the confirmation: the next check that only reads sees it at once.
    assert opened.store._analysis_guard(_identity(), confirmed=True)["stopped"] is True


def test_a_guard_reclaimed_by_another_attempt_is_refused(opened):
    run = {
        "id": "run-1", "run_id": "run-1", "user_id": "owner", "conversation_id": "conversation-1",
        "attempt_index": 1, "planner_contract_version": 2, "status": "running",
        "plan": {"planner_contract_version": 2, "steps": [{"step_id": "analyze", "enabled": True}]},
        "execution_lease": {"token": "server-attempt-token", "claim_id": None},
    }
    bound = opened.store.for_orchestration_execution(
        "owner", "conversation-1", "run-1", guard_token="server-attempt-token",
        check_execution=lambda: deepcopy(run),
    )
    service = results_module.OrchestrationResults(bound, opened.service.access)
    _open_and_read(service, opened.reference)
    # Another attempt takes the guard over: its token changes.
    guard = _guard(opened.fixture.container)
    taken = {key: value for key, value in guard.items() if not key.startswith("_")}
    taken.update(token="another-attempt-token")
    opened.fixture.container.replace_item(
        item=guard["id"], body=taken, etag=guard["_etag"], match_condition=MatchConditions.IfNotModified,
    )
    # A write reads the guard now and is refused at once.
    with pytest.raises(store_module.AnalysisWorkUnitConflictError):
        bound.save_orchestration(
            "owner", "conversation-1", "run-1", "analyze", {"stale": True},
            guard_token="server-attempt-token", require_analysis_guard=True,
        )
    # A check that only reads is refused once the interval ends.
    opened.clock.value += confirmation_module.CONFIRMATION_SECONDS
    with pytest.raises(store_module.AnalysisWorkUnitConflictError):
        service.open_result(opened.reference)


def test_a_forgotten_confirmation_reads_now(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(confirmation_module, "time", SimpleNamespace(monotonic=clock.monotonic))
    calls = []
    confirmed = confirmation_module.Confirmation(lambda: calls.append(1) or {"id": "guard"})
    confirmed()
    confirmed()
    assert len(calls) == 1
    confirmed.forget()
    confirmed()
    assert len(calls) == 2


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
