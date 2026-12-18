#!/usr/bin/env python3
# test_workflow_record_authorization_cost.py
"""
Functional test for the cost of reading a workflow's saved records and the checks each read keeps.
Version: 1.0.282
Implemented in: 1.0.282

This test ensures that a saved record input proves its lineage once and that reading its records
one at a time proves nothing again, so a loop's cost grows with its items and not their square;
that the worker's kept lineage reaches a reader opened with the runner's copy of the workflow; and
that every read still stops when the run is deleted, the reader loses a publication destination,
the result being read is changed or removed, the run is cancelled, or a document item is withdrawn.
It also ensures that a worker hashes the definition it runs once, and that every identity it
derives is the one derived without that memo. Calls are counted, never timed.
"""

import collections
import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_workflow_for_each_execution as loops  # noqa: E402
from functions_analysis_access import AnalysisResultUnavailable  # noqa: E402
import functions_workflow_identity as identities  # noqa: E402
from functions_workflow_execution import workflow_execution_scope  # noqa: E402
from functions_workflow_iterations import load_frozen_item_value  # noqa: E402
from functions_workflow_limit_policy import WorkflowLoopInputError  # noqa: E402
from functions_workflow_definitions import WORKFLOW_DEFINITION_FIELDS  # noqa: E402
from functions_workflow_node_results import (  # noqa: E402
    _IDENTITY_FIELDS, WorkflowLineageAuthorization, open_workflow_record_input,
)
from functions_workflow_result_store import WorkflowResultIntegrityError, WorkflowResultStore  # noqa: E402
from functions_workflow_runtime_store import (  # noqa: E402
    CONTROL_ID, WorkflowRuntimeConflict, WorkflowRuntimeLease, WorkflowRuntimeStore,
)
from functions_workflow_structured_execution import StructuredWorkflowExecution  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

MINIMUM_VERSION = "1.0.282"
PUBLICATION = {
    "version": 1, "id": "receipt-source", "document_id": "published-source",
    "destination": {"workspace_scope": "group", "group_id": "group"},
}


class Counts:
    """How many proofs, control reads and saved-result loads the product code makes."""

    def __init__(self, monkeypatch):
        self.calls = collections.Counter()
        for owner, name, key in (
            (WorkflowLineageAuthorization, "_children", "proofs"),
            (WorkflowLineageAuthorization, "_walk", "walks"),
            (WorkflowRuntimeStore, "_read_control", "control_reads"),
            (WorkflowResultStore, "load", "loads"),
        ):
            monkeypatch.setattr(owner, name, self._counted(getattr(owner, name), key))

    def _counted(self, real, key):
        def counted(*args, **kwargs):
            self.calls[key] += 1
            return real(*args, **kwargs)

        return counted

    def taken(self):
        """The counts since the last call."""
        current, self.calls = dict(self.calls), collections.Counter()
        return collections.defaultdict(int, current)


class Destination:
    """The live destination check: who may read each publication right now."""

    def __init__(self, monkeypatch):
        self.denied, self.checks = set(), []
        monkeypatch.setattr("functions_artifact_publication_access.authorize_publication_status_read", self)

    def __call__(self, user_id, status, *, actor_user_id):
        assert actor_user_id == "owner"
        self.checks.append((user_id, status["id"]))
        if (user_id, status["id"]) in self.denied:
            raise PermissionError("Publication destination access could not be confirmed.")


def rows(count):
    return [{"record": index, "value": f"value-{index}"} for index in range(count)]


def finished_loop(monkeypatch, count, *, published=False):
    """A finished source, For each and Collect run, and the receipt of its collected records."""
    if published:
        real = loops.build_workflow_task_result

        def build(result, **kwargs):
            envelope = real(result, **kwargs)
            if kwargs["task"]["id"] == "source":
                envelope["publication"] = copy.deepcopy(PUBLICATION)
            return envelope

        monkeypatch.setattr(loops, "build_workflow_task_result", build)
    workflow, store, container, _ = loops.loop_runtime(monkeypatch)
    flow, _ = loops.execute_loop(workflow, store, rows(count))
    assert flow.finished and not flow.failed
    return workflow, store, container, flow.final_outputs[0]


def lineage_proofs(count):
    """The proofs under a collected result: the Collect result, its frozen loop, the source result
    and its receipt, the loop's source record receipt, and for each record a receipt, a result, a
    path and a frozen item."""
    return 4 * count + 5


def open_collected(workflow, receipt, **options):
    return open_workflow_record_input(
        workflow, "run", receipt["producer"], receipt["result_ref"], output_name="records", **options,
    )


def read_one_at_a_time(reader):
    return [reader.read_records(offset=index, limit=1)[0][0] for index in range(reader.record_count)]


def stored(container, kind):
    """The stored rows of the run whose id names ``kind``."""
    return [key for key in container.items if kind in str(key[1])]


@pytest.mark.parametrize("count", [10, 20, 40])
def test_reading_records_one_at_a_time_proves_the_lineage_once(monkeypatch, count):
    workflow, _, _, receipt = finished_loop(monkeypatch, count)
    counts = Counts(monkeypatch)

    reader = open_collected(workflow, receipt)
    opened = counts.taken()
    assert opened["walks"] == 1
    assert opened["proofs"] == lineage_proofs(count)

    records = read_one_at_a_time(reader)
    assert records == rows(count)
    read = counts.taken()
    assert (read["walks"], read["proofs"]) == (0, 0)
    assert read["control_reads"] == count


def test_a_read_costs_the_same_however_many_records_the_loop_has(monkeypatch):
    per_read = {}
    for count in (10, 40):
        with pytest.MonkeyPatch.context() as patch:
            workflow, _, _, receipt = finished_loop(patch, count)
            reader = open_collected(workflow, receipt)
            reader.read_records(offset=0, limit=1)
            counts = Counts(patch)
            for index in range(1, 6):
                reader.read_records(offset=index, limit=1)
            taken = counts.taken()
            per_read[count] = (taken["proofs"], taken["control_reads"], taken["loads"])
    assert per_read[10] == per_read[40]
    assert per_read[40][:2] == (0, 5)


def test_the_whole_lineage_is_proved_in_proportion_to_its_records(monkeypatch):
    proofs = {}
    for count in (10, 20, 40):
        with pytest.MonkeyPatch.context() as patch:
            workflow, _, _, receipt = finished_loop(patch, count)
            counts = Counts(patch)
            read_one_at_a_time(open_collected(workflow, receipt))
            proofs[count] = counts.taken()["proofs"]
    assert proofs[20] - proofs[10] == 4 * 10
    assert proofs[40] - proofs[20] == 4 * 20


def worker(workflow, store):
    lease = WorkflowRuntimeLease(store, owner_id="reader-worker")
    lease.__enter__()
    return lease, StructuredWorkflowExecution(store, lease, workflow, "run", settings=None)


def test_the_workers_kept_lineage_reaches_a_reader_opened_with_the_runners_copy(monkeypatch):
    workflow, store, _, receipt = finished_loop(monkeypatch, 10)
    # The runner reads through its own copy, which carries fields the worker's snapshot does not.
    runner_copy = {**workflow, "_run_clock": {"started_at": "2026-01-01T00:00:00+00:00"}, "_workflow_actor_user_id": "owner"}
    lease, execution = worker(workflow, store)
    try:
        with workflow_execution_scope(execution):
            counts = Counts(monkeypatch)
            matched = WorkflowLineageAuthorization(runner_copy, "run")
            assert matched._proof_cache is execution.lineage_proof_cache
            open_collected(runner_copy, receipt)
            first = counts.taken()
            open_collected(runner_copy, receipt)
            second = counts.taken()
            assert first["proofs"] == lineage_proofs(10)
            assert (second["walks"], second["proofs"]) == (1, 0)
    finally:
        lease.__exit__(None, None, None)


@pytest.mark.parametrize("field", _IDENTITY_FIELDS)
def test_definitions_that_differ_in_any_identity_field_never_share_proofs(monkeypatch, field):
    workflow, store, _, _ = finished_loop(monkeypatch, 3)
    other = {**workflow, field: {"differs": field}}
    lease, execution = worker(workflow, store)
    try:
        with workflow_execution_scope(execution):
            different = WorkflowLineageAuthorization(other, "run")
            same = WorkflowLineageAuthorization(dict(workflow), "run")
            assert different._proof_cache is None
            assert same._proof_cache is execution.lineage_proof_cache
    finally:
        lease.__exit__(None, None, None)


def test_the_comparison_covers_everything_an_identity_is_derived_from():
    # _execution_digest hashes the scope, the workflow id and the revision of these definition fields.
    assert set(_IDENTITY_FIELDS) == {"id", "user_id", "group_id", *WORKFLOW_DEFINITION_FIELDS}


@pytest.mark.parametrize("change", [
    lambda copy_: copy_.update(name="Another name"),
    lambda copy_: copy_.update(id="another-workflow"),
    lambda copy_: copy_.update(user_id="another-owner"),
    lambda copy_: copy_["tasks"][0].update(instructions="Another instruction."),
], ids=["name", "workflow-id", "owner", "task"])
def test_another_definition_never_gets_the_workers_kept_lineage(monkeypatch, change):
    workflow, store, _, _ = finished_loop(monkeypatch, 3)
    other = copy.deepcopy(workflow)
    change(other)
    lease, execution = worker(workflow, store)
    try:
        with workflow_execution_scope(execution):
            another_definition = WorkflowLineageAuthorization(other, "run")
            another_run = WorkflowLineageAuthorization(workflow, "another-run")
            assert another_definition._proof_cache is None
            assert another_run._proof_cache is None
    finally:
        lease.__exit__(None, None, None)


def test_a_deleted_run_stops_the_next_read(monkeypatch):
    workflow, store, _, receipt = finished_loop(monkeypatch, 5)
    reader = open_collected(workflow, receipt)
    first, _ = reader.read_records(offset=0, limit=1)
    assert first == rows(1)
    store.tombstone()
    with pytest.raises(WorkflowRuntimeConflict):
        reader.read_records(offset=1, limit=1)
    with pytest.raises(WorkflowRuntimeConflict):
        reader.recheck()


def test_a_missing_control_row_stops_the_next_read(monkeypatch):
    workflow, _, container, receipt = finished_loop(monkeypatch, 5)
    reader = open_collected(workflow, receipt)
    reader.read_records(offset=0, limit=1)
    removed = [key for key in container.items if key[1] == CONTROL_ID]
    assert len(removed) == 1
    del container.items[removed[0]]
    with pytest.raises(WorkflowRuntimeConflict):
        reader.read_records(offset=1, limit=1)


@pytest.mark.parametrize("reads", ["read_records", "record_page", "iter_records", "recheck"])
def test_a_reader_who_loses_a_publication_destination_is_stopped_at_the_next_read(monkeypatch, reads):
    destination = Destination(monkeypatch)
    workflow, _, _, receipt = finished_loop(monkeypatch, 5, published=True)
    reader = open_collected(workflow, receipt, reader_user_id="viewer")
    assert ("viewer", PUBLICATION["id"]) in destination.checks
    read = {
        "read_records": lambda: reader.read_records(offset=1, limit=1),
        "record_page": lambda: reader.record_page(offset=1, limit=1),
        "iter_records": lambda: list(reader.iter_records()),
        "recheck": reader.recheck,
    }[reads]

    before = len(destination.checks)
    read()
    assert destination.checks[before:] == [("viewer", PUBLICATION["id"])]

    destination.denied.add(("viewer", PUBLICATION["id"]))
    with pytest.raises(PermissionError):
        read()
    # Another reader's access is their own.
    open_collected(workflow, receipt, reader_user_id="owner").read_records(offset=0, limit=1)


def test_every_read_checks_the_destination_again_and_never_keeps_a_decision(monkeypatch):
    destination = Destination(monkeypatch)
    workflow, _, _, receipt = finished_loop(monkeypatch, 5, published=True)
    reader = open_collected(workflow, receipt, reader_user_id="viewer")
    destination.checks.clear()
    read_one_at_a_time(reader)
    assert destination.checks == [("viewer", PUBLICATION["id"])] * 5
    destination.denied.add(("viewer", PUBLICATION["id"]))
    with pytest.raises(PermissionError):
        reader.recheck()
    destination.denied.clear()
    first, _ = reader.read_records(offset=0, limit=1)
    assert first == rows(1)


def result_rows(container, reference):
    return [key for key in container.items if reference["sha256"] in str(key[1])]


def test_the_result_being_read_changed_in_storage_stops_the_next_read(monkeypatch):
    workflow, _, container, receipt = finished_loop(monkeypatch, 5)
    reader = open_collected(workflow, receipt)
    reader.read_records(offset=0, limit=1)
    chunks = [key for key in result_rows(container, receipt["result_ref"]) if "payload" in container.items[key]]
    assert chunks, "The collected result's stored chunk was not found."
    row = container.items[chunks[0]]
    assert "records" in row["payload"]
    row["payload"] = row["payload"].replace("records", "RECORDS", 1)
    with pytest.raises(WorkflowResultIntegrityError):
        reader.read_records(offset=1, limit=1)


def test_the_result_being_read_removed_from_storage_stops_the_next_read(monkeypatch):
    workflow, _, container, receipt = finished_loop(monkeypatch, 5)
    reader = open_collected(workflow, receipt)
    reader.read_records(offset=0, limit=1)
    keys = result_rows(container, receipt["result_ref"])
    assert keys, "The collected result's stored rows were not found."
    for key in keys:
        del container.items[key]
    with pytest.raises(Exception) as refused:
        reader.read_records(offset=1, limit=1)
    assert type(refused.value).__name__ == "CosmosResourceNotFoundError"


def test_a_changed_saved_row_under_the_result_is_refused_when_the_lineage_is_next_opened(monkeypatch):
    workflow, _, container, receipt = finished_loop(monkeypatch, 5)
    reader = open_collected(workflow, receipt)
    upstream = reader.manifest["frozen_loop"]["manifest_ref"]["sha256"]
    reader.read_records(offset=0, limit=1)
    chunks = [key for key in container.items if upstream in str(key[1]) and "payload" in container.items[key]]
    assert chunks, "The frozen loop manifest's stored chunk was not found."
    row = container.items[chunks[0]]
    assert "membership_sha256" in row["payload"]
    row["payload"] = row["payload"].replace("membership_sha256", "membership_SHA256", 1)
    with pytest.raises((WorkflowResultIntegrityError, AnalysisResultUnavailable)):
        open_collected(workflow, receipt)


def test_a_cancelled_run_stops_the_worker_beside_its_next_read(monkeypatch):
    workflow, store, _, receipt = finished_loop(monkeypatch, 5)
    lease, execution = worker(workflow, store)
    try:
        with workflow_execution_scope(execution):
            reader = open_collected(workflow, receipt)
            execution.check()
            reader.read_records(offset=0, limit=1)
            store.request_cancel(actor_user_id="owner", request_id="cancel-request")
            with pytest.raises(WorkflowRuntimeConflict):
                execution.check()
    finally:
        try:
            lease.__exit__(None, None, None)
        except WorkflowRuntimeConflict:
            pass


# reauthorize_workflow_loop_document refuses each of these from the document's current state
# (test_workflow_loop_inputs.py); here every read of a frozen item is shown to ask it again.
REFUSALS = {
    "withdrawn": WorkflowLoopInputError("The selected workflow input is unavailable."),
    "held": WorkflowLoopInputError("The selected workflow input is unavailable."),
    "changed": WorkflowLoopInputError("A workflow input changed.", code="workflow_loop_source_changed"),
}


@pytest.mark.parametrize("refusal", sorted(REFUSALS))
def test_a_withdrawn_held_or_changed_document_item_stops_the_next_read_of_it(monkeypatch, refusal):
    allowed = {"value": True}
    checked = []

    def reauthorize(workflow, item, *, actor_user_id, **kwargs):
        checked.append((item["item_id"], actor_user_id))
        if not allowed["value"]:
            raise REFUSALS[refusal]
        return item

    monkeypatch.setattr("functions_workflow_loop_inputs.reauthorize_workflow_loop_document", reauthorize)
    item = {"kind": "document", "item_id": "a" * 64, "index": 0, "document": {"document_id": "document"}}
    workflow = {"id": "workflow", "user_id": "owner"}

    first = load_frozen_item_value(workflow, "run", {}, item, reader_user_id="owner")
    second = load_frozen_item_value(workflow, "run", {}, item, reader_user_id="owner")
    assert (first["value"], second["key"]) == (item["document"], item["item_id"])
    assert checked == [(item["item_id"], "owner")] * 2
    allowed["value"] = False
    with pytest.raises(AnalysisResultUnavailable) as refused:
        load_frozen_item_value(workflow, "run", {}, item, reader_user_id="owner")
    assert refused.value.code == (REFUSALS[refusal].code or "analysis_source_unavailable")


def count_definition_hashes(monkeypatch):
    real, calls = identities.workflow_definition_revision, []

    def counted(workflow):
        calls.append(1)
        return real(workflow)

    monkeypatch.setattr(identities, "workflow_definition_revision", counted)
    return calls


def node_identities(workflow, count):
    """Every identity a loop over ``count`` items derives for its body and Collect."""
    loop = next(node for node in workflow["flow"]["nodes"] if node["kind"] == "for_each")
    body = loop["body"]["nodes"][0]
    derived = [identities.workflow_execution_id(workflow, "run", loop["id"])]
    for index in range(count):
        path = [{"loop_id": loop["id"], "item_id": f"{index:064x}", "index": index % loop["max_items"]}]
        execution_id = identities.workflow_execution_id(workflow, "run", body["id"], path)
        derived.append(identities.workflow_node_identity(
            workflow, "run", body["id"], execution_id, 1, task_id=body.get("task_id"), iteration_path=path,
        ))
    return derived


@pytest.mark.parametrize("count", [10, 100])
def test_a_worker_hashes_its_definition_once_for_every_identity(monkeypatch, count):
    workflow, _, _, _ = finished_loop(monkeypatch, 3)
    runner_copy = {**workflow, "_run_clock": {"started_at": "2026-01-01T00:00:00+00:00"}}
    unscoped = node_identities(workflow, count)
    hashes = count_definition_hashes(monkeypatch)
    with identities.workflow_definition_scope(workflow):
        scoped = node_identities(workflow, count) + node_identities(runner_copy, count)
    assert len(hashes) == 1
    assert scoped == unscoped + unscoped


@pytest.mark.parametrize("change", [
    lambda copy_: copy_.update(task_prompt=copy_.get("task_prompt", "") + " [Workflow run time]"),
    lambda copy_: copy_.update(name="Another name"),
    lambda copy_: copy_["tasks"][0].update(instructions="Another instruction."),
], ids=["extended-prompt", "name", "nested-task"])
def test_a_copy_with_a_field_of_its_own_is_hashed_as_before(monkeypatch, change):
    workflow, _, _, _ = finished_loop(monkeypatch, 3)
    other = {**workflow, "tasks": copy.deepcopy(workflow["tasks"])}
    change(other)
    expected = node_identities(other, 3)
    with identities.workflow_definition_scope(workflow):
        derived = node_identities(other, 3)
        own = node_identities(workflow, 3)
    assert derived == expected
    assert derived != own


@pytest.mark.parametrize("change", [
    lambda workflow: workflow["tasks"].append(copy.deepcopy(workflow["tasks"][0])),
    lambda workflow: workflow["tasks"][0].update(instructions="Changed during the run."),
    lambda workflow: workflow["flow"]["nodes"][0].update(label="Changed during the run."),
    lambda workflow: workflow["limits"].update(deadline_seconds=60),
], ids=["task-appended", "task-key-set", "flow-key-set", "limits-key-set"])
def test_a_field_changed_in_place_during_the_run_is_hashed_again(monkeypatch, change):
    workflow, _, _, _ = finished_loop(monkeypatch, 3)
    runner_copy = {**workflow, "_run_clock": {"started_at": "2026-01-01T00:00:00+00:00"}}
    with identities.workflow_definition_scope(workflow):
        before = node_identities(runner_copy, 3)
        change(workflow)
        after_snapshot = node_identities(workflow, 3)
        after_copy = node_identities(runner_copy, 3)
    assert after_snapshot == after_copy == node_identities(workflow, 3)
    assert after_snapshot != before


def test_a_copy_without_a_field_the_worker_holds_as_none_is_hashed_as_before(monkeypatch):
    workflow, _, _, _ = finished_loop(monkeypatch, 3)
    workflow["alert_rules"] = None
    without = {name: value for name, value in workflow.items() if name != "alert_rules"}
    expected = node_identities(without, 3)
    with identities.workflow_definition_scope(workflow):
        derived = node_identities(without, 3)
        own = node_identities(workflow, 3)
    assert derived == expected
    assert derived != own


def test_the_memo_ends_with_its_worker(monkeypatch):
    workflow, _, _, _ = finished_loop(monkeypatch, 3)
    with identities.workflow_definition_scope(workflow):
        node_identities(workflow, 3)
    hashes = count_definition_hashes(monkeypatch)
    node_identities(workflow, 3)
    # Without the memo, the loop and each item's execution and node identity hash the definition.
    assert len(hashes) == 1 + 2 * 3


def test_version_is_at_least_the_fix_release():
    assert_app_version_at_least(MINIMUM_VERSION)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
