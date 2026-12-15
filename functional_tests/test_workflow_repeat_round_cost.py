# test_workflow_repeat_round_cost.py
#!/usr/bin/env python3
"""
Functional test for the cost of a Repeat round and the lineage checks behind it.
Version: 1.0.238
Implemented in: 1.0.238

This test ensures that a Repeat round costs the same at any round number, that one
lineage walk reads each journal row once, and that the kept lineage never stands in
for a reader's own publication check or for a row that changed between walks.
"""

import collections
import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import functions_workflow_node_results as node_results
from functions_analysis_access import AnalysisResultUnavailable, build_analysis_access
from functions_workflow_execution import current_workflow_execution
from functions_workflow_execution_history import workflow_execution_history
from functions_workflow_journal import journal_record_id
from functions_workflow_node_results import WorkflowLineageAuthorization
from functions_workflow_repeat_state import load_repeat_admission, repeat_identity
from functions_workflow_runtime_store import CONTROL_ID
from test_workflow_repeat_execution import execute_repeat, repeat_head, repeat_runtime


def source(number):
    return {
        "document_id": f"document-{number}", "file_name": f"fictional-{number}.txt", "scope": "personal",
        "scope_id": "owner", "version": 1, "revision_family_id": f"family-{number}", "sha256": f"{number:064x}",
        "source_revision_sha256": f"{number:064x}",
    }


def publication(number):
    return {
        "version": 1, "id": f"receipt-{number}", "document_id": f"published-{number}",
        "destination": {"workspace_scope": "group", "group_id": "group"},
    }


class Destination:
    """The live destination check: who may read each publication right now."""

    def __init__(self, monkeypatch):
        self.denied, self.checks = set(), []
        monkeypatch.setattr("functions_artifact_publication.authorize_publication_status_read", self)

    def __call__(self, user_id, status, *, actor_user_id):
        assert actor_user_id == "owner"
        self.checks.append((user_id, status["id"]))
        if (user_id, status["id"]) in self.denied:
            raise PermissionError("Publication destination access could not be confirmed.")


def contribute(sources=(), publications=()):
    """Give the body results of the named rounds their own source or publication."""

    def transform(task, envelope):
        execution = current_workflow_execution()
        if task["id"] != "body":
            return
        iteration = execution.iteration_path[-1]["iteration"]
        if iteration in sources:
            envelope["analysis_access"] = build_analysis_access([source(iteration)])
        if iteration in publications:
            envelope["publication"] = publication(iteration)

    return transform


def at_round(number, action, *, target):
    """A body that runs ``action`` inside the worker at one round, with every earlier round walked."""

    def result(task, resolved, execution):
        if task["id"] == "source":
            value = {"count": 0, "ready": False}
        else:
            if execution.iteration_path[-1]["iteration"] == number:
                action(execution)
            count = resolved["values"]["state"]["count"] + 1
            value = {"count": count, "ready": count >= target}
        return {"reply": "", "authoritative_result": {"kind": "json", "value": value}}

    return result


def walk_round(workflow, store, iteration, reader="owner"):
    authorization = WorkflowLineageAuthorization(workflow, "run", reader_user_id=reader, store=store)
    authorization.walk([("admission", repeat_identity(workflow, "run", "repeat", []), iteration)])
    return authorization


def test_round_reads_and_walk_steps_do_not_grow_with_the_round_number(monkeypatch):
    workflow, store, container, _, _ = repeat_runtime(monkeypatch, maximum=80, policy=80)
    counts, marks = collections.Counter(), []

    def counted(target, name, label):
        original = getattr(target, name)

        def wrapper(*args, **kwargs):
            counts[label] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(target, name, wrapper)

    for name in ("read_item", "replace_item", "create_item", "execute_item_batch"):
        counted(container, name, name)
    # Every proof a walk reaches, new or kept, is digested once; every new one is also expanded.
    counted(node_results, "canonical_digest", "walk_steps")
    counted(WorkflowLineageAuthorization, "_children", "expanded_proofs")

    class Calls(list):
        def append(self, value):
            marks.append(dict(counts))
            super().append(value)

    flow, _ = execute_repeat(workflow, store, target=80, calls=Calls())
    assert flow.finished

    def window(low, high):
        return {name: marks[high][name] - marks[low][name] for name in counts if name in marks[low]}

    early, late = window(10, 30), window(55, 75)
    assert early["expanded_proofs"] > 0 and early["walk_steps"] > 0 and early["read_item"] > 0
    # A handful of reads per window depend on how many lease renewals fall in it.
    for name, value in early.items():
        assert late[name] <= value + 10, (name, value, late[name])


def test_one_walk_reads_the_control_row_and_each_journal_row_once(monkeypatch):
    workflow, store, container, _, _ = repeat_runtime(monkeypatch)
    execute_repeat(workflow, store, target=20)
    reads, original = collections.Counter(), container.read_item

    def read_item(item, partition_key, **kwargs):
        reads[item] += 1
        return original(item=item, partition_key=partition_key, **kwargs)

    monkeypatch.setattr(container, "read_item", read_item)
    walk_round(workflow, store, 19)
    assert reads[CONTROL_ID] == 1
    journal = {item: count for item, count in reads.items() if item.startswith("workflow-journal:")}
    assert len(journal) > 60 and set(journal.values()) == {1}
    # The next walk keeps none of them.
    reads.clear()
    walk_round(workflow, store, 19)
    assert reads[CONTROL_ID] == 1 and {item for item in reads if item in journal} == set(journal)


def test_cold_history_reads_stay_proportional_to_the_rounds_before_it(monkeypatch):
    workflow, store, container, _, _ = repeat_runtime(monkeypatch)
    execute_repeat(workflow, store, target=25)
    reads, original = [], container.read_item

    def read_item(item, partition_key, **kwargs):
        reads.append(item)
        return original(item=item, partition_key=partition_key, **kwargs)

    monkeypatch.setattr(container, "read_item", read_item)
    workflow_execution_history(
        workflow, "run", reader_user_id="owner", node_id="body-node", iteration_path=[{"loop_id": "repeat", "iteration": 24}],
    )
    assert len(reads) <= 25 * 12 + 20, len(reads)


def test_kept_lineage_never_answers_for_another_reader(monkeypatch):
    destination = Destination(monkeypatch)
    destination.denied.add(("member", "receipt-0"))
    workflow, store, _, _, _ = repeat_runtime(monkeypatch)
    seen = []

    def check(execution):
        expanded = []
        original = WorkflowLineageAuthorization._children

        def children(self, proof, reads):
            expanded.append(proof[0])
            return original(self, proof, reads)

        with monkeypatch.context() as patch:
            patch.setattr(WorkflowLineageAuthorization, "_children", children)
            destination.checks.clear()
            walk_round(workflow, store, 8)
            assert expanded == [], "The rounds before this one are already walked."
            assert destination.checks == [("owner", "receipt-0")]
            # The owner's allowed walk is the one that was kept; this reader is still denied.
            for _ in range(2):
                with pytest.raises(PermissionError):
                    walk_round(workflow, store, 8, reader="member")
            destination.denied.clear()
            walk_round(workflow, store, 8, reader="member")
            assert destination.checks[1:] == [("member", "receipt-0")] * 3 and expanded == []
        seen.append(True)

    flow, _ = execute_repeat(
        workflow, store, target=10, result_for_task=at_round(8, check, target=10),
        envelope_transform=contribute(publications={0}),
    )
    assert flow.finished and seen == [True]


def test_every_early_publication_is_checked_again_at_every_later_walk(monkeypatch):
    destination = Destination(monkeypatch)
    workflow, store, _, _, _ = repeat_runtime(monkeypatch)

    def check(execution):
        destination.checks.clear()
        walk_round(workflow, store, 9)
        assert sorted(destination.checks) == [("owner", "receipt-0"), ("owner", "receipt-3"), ("owner", "receipt-7")]

    flow, _ = execute_repeat(
        workflow, store, target=12, result_for_task=at_round(9, check, target=12),
        envelope_transform=contribute(publications={0, 3, 7}),
    )
    assert flow.finished


def test_a_publication_revoked_after_its_lineage_was_kept_stops_the_next_walk(monkeypatch):
    destination = Destination(monkeypatch)
    workflow, store, _, _, _ = repeat_runtime(monkeypatch)
    seen = []

    def revoke(execution):
        walk_round(workflow, store, 6)
        destination.denied.add(("owner", "receipt-1"))
        with pytest.raises(PermissionError):
            walk_round(workflow, store, 6)
        seen.append(True)

    # The worker's own next walk meets the same denial, so the run does not go on.
    with pytest.raises(PermissionError):
        execute_repeat(
            workflow, store, target=10, result_for_task=at_round(6, revoke, target=10),
            envelope_transform=contribute(publications={1}),
        )
    assert seen == [True]


def test_kept_lineage_reports_the_same_sources_as_a_first_walk(monkeypatch):
    workflow, store, _, _, _ = repeat_runtime(monkeypatch)
    kept = []

    def check(execution):
        access = walk_round(workflow, store, 11).access()
        assert len(execution.lineage_proof_cache["sources"]) == access["source_count"]
        kept.append(access)

    execute_repeat(
        workflow, store, target=14, result_for_task=at_round(11, check, target=14),
        envelope_transform=contribute(sources=set(range(14))),
    )
    first = walk_round(workflow, store, 11).access()
    assert kept[0]["source_count"] == first["source_count"] == 11

    def names(access):
        return sorted(entry["document_id"] for entry in access["sources"])

    assert names(kept[0]) == names(first) == sorted(f"document-{number}" for number in range(11))


@pytest.mark.parametrize("same_authorization", [True, False])
def test_a_row_changed_between_walks_is_read_again_by_the_next_walk(monkeypatch, same_authorization):
    workflow, store, container, _, _ = repeat_runtime(monkeypatch)
    execute_repeat(workflow, store, target=6)
    identity = repeat_identity(workflow, "run", "repeat", [])
    authorization = walk_round(workflow, store, 2)
    if not same_authorization:
        authorization = WorkflowLineageAuthorization(workflow, "run", reader_user_id="owner", store=store)
    head = container.items["run", journal_record_id("loop", identity["execution_id"])]
    saved = copy.deepcopy(head["payload"])
    head["payload"]["state"] = "altered"
    with pytest.raises(AnalysisResultUnavailable):
        authorization.walk([("admission", identity, 5)])
    head["payload"] = saved
    walk_round(workflow, store, 5)


def test_a_run_deleted_between_walks_is_seen_by_the_next_walk(monkeypatch):
    workflow, store, container, _, _ = repeat_runtime(monkeypatch)
    execute_repeat(workflow, store, target=4)
    walk_round(workflow, store, 3)
    container.items["run", CONTROL_ID]["deleted"] = True
    with pytest.raises(Exception) as error:
        walk_round(workflow, store, 3)
    assert getattr(error.value, "code", None) == "not_found"


def test_kept_lineage_belongs_to_one_run_and_one_worker_request(monkeypatch):
    workflow, store, _, _, _ = repeat_runtime(monkeypatch)
    seen = []

    def check(execution):
        assert WorkflowLineageAuthorization(workflow, "run", store=store)._proof_cache is execution.lineage_proof_cache
        assert WorkflowLineageAuthorization(workflow, "another-run", store=store)._proof_cache is None
        assert WorkflowLineageAuthorization({**workflow, "name": "Changed"}, "run", store=store)._proof_cache is None
        seen.append(True)

    execute_repeat(workflow, store, target=3, result_for_task=at_round(1, check, target=3))
    assert seen == [True]
    # Outside the worker nothing is kept.
    assert WorkflowLineageAuthorization(workflow, "run", store=store)._proof_cache is None
    assert repeat_head(workflow, store)["completed_count"] == 3
    assert load_repeat_admission(workflow, "run", repeat_identity(workflow, "run", "repeat", []), 2, store=store)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
