#!/usr/bin/env python3
# test_orchestration_comparison_reply_whitespace.py
"""
Functional test for a document comparison whose model reply has a space or a line break at its ends.
Version: 1.0.16
Implemented in: 1.0.16

This test ensures that a document comparison step completes, with its report, when a pairwise
comparison reply, or the reply that reduces several of them, starts or ends with a space or a
line break, as a model reply may. The answer model returns a reply as written, and the
comparison kept each pairwise reply as written as an item of its saved ``comparison-v1``
value, whose contract refuses an item text with a space at either end
(``result_identity_invalid``): the step failed before any report existed. The comparison now
keeps a reply's text without the space around it where the reply becomes its text, as the
other comparison paths and document analysis do. The contract is unchanged, so every saved
comparison, and every reader of one, keeps its form. An item's target name is held to the same
rule, and a target whose stored file name has a space at its ends is named without it by its
analysis, so it is compared as well. Every run goes through the real harness,
the production model call, the real comparison producer, the real result store and the real
renderer; only source, model and storage I/O are doubled.
"""

import importlib
import os
import sys
from copy import deepcopy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_orchestration_internal_analysis import findings_from_original_source  # noqa: E402
from test_orchestration_reason_render_pipeline import download_outputs  # noqa: E402
from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.document_analysis import original_document  # noqa: E402
from test_support.orchestration_harness_execution import decoded_frames, render_step  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

SLICE = "<DocumentSlice>\n"
PAIRWISE = "You are comparing two documents"
REDUCTION = "You are consolidating pairwise document comparisons"
SEEDS = {"document_ids": ["document-1", "target-1", "target-2"], "doc_scope": "personal"}
COMPARISON = "# Comparison\n\nThe target keeps items 000 to 002 of the source.\n\nLAST-COMPARISON"


@pytest.fixture
def comparison_io(harness, monkeypatch):
    """A source and two targets the owner can read, through the real source owners."""
    search = importlib.import_module("functions_search_service")
    screening = importlib.import_module("content_screening.access")
    mixed = importlib.import_module("functions_mixed_source_orchestration")
    documents = {
        identifier: original_document(
            identifier, [f"Item {index:03} contains original source detail." for index in range(count)],
        )
        for identifier, count in (("document-1", 5), ("target-1", 3), ("target-2", 3))
    }
    for entry in documents.values():
        entry["document"].update(user_id="owner", _etag="source-revision-1")

    def read_document(document_id, user_id, group_id=None, public_workspace_id=None, **kwargs):
        if (
            user_id != "owner" or document_id not in documents
            or group_id is not None or public_workspace_id is not None
        ):
            raise PermissionError("The selected fixture document is unavailable.")
        return deepcopy(documents[document_id]["document"])

    def read_chunks(document_id, user_id, **kwargs):
        read_document(document_id, user_id, **kwargs)
        return deepcopy(documents[document_id]["chunks"])

    monkeypatch.setattr(screening, "_read_authorized_document", read_document)
    monkeypatch.setattr(search, "get_document_record", read_document)
    monkeypatch.setattr(search, "get_ordered_document_chunks", read_chunks)
    monkeypatch.setattr(mixed, "_default_document_context_batch_resolver", lambda **kwargs: [
        {
            "document": read_document(identifier, kwargs["user_id"]), "scope": "personal",
            "group_id": None, "public_workspace_id": None,
        }
        for identifier in kwargs["document_ids"]
    ])
    return documents


def _content(call):
    return call["messages"][-1]["content"]


def _replies(harness, pairwise, reduction=None):
    """Source summaries from their original source; each comparison call takes its next reply."""
    pairwise = list(pairwise)

    def reply():
        prompt = _content(harness.model_calls[-1])
        if SLICE in prompt:
            return findings_from_original_source(prompt)
        if prompt.startswith(PAIRWISE) and pairwise:
            return pairwise.pop(0)
        if prompt.startswith(REDUCTION) and reduction is not None:
            return reduction
        raise AssertionError("The comparison made a model call the test did not expect.")

    return reply


def _compare_step(targets):
    return {
        "step_id": "compare", "capability_id": "document_compare",
        "arguments": {
            "left_document_id": "document-1", "right_document_ids": list(targets),
            "doc_scope": "personal", "comparison_prompt": "Compare all original source details.",
        },
        "outputs": [
            {"name": "comparison", "kind": "comparison-v1"},
            {"name": "coverage", "kind": "structured-v1"},
            {"name": "report", "kind": "markdown-v1"},
        ],
    }


def _steps(harness):
    return {row["step_id"]: row for row in harness.run_store.list_run_steps(harness.run_id, "owner", "conversation-1")}


def _run(harness, targets, replies):
    harness.create(
        [_compare_step(targets), render_step("report", "md", source="compare", output="report")],
        replies=[replies] * 30, seeds=deepcopy(SEEDS), original_seeds=deepcopy(SEEDS),
    )
    execution = harness.prepare()
    done = decoded_frames(execution.execute())[-1]
    steps = _steps(harness)
    assert steps["compare"]["status"] == "completed", steps["compare"].get("failure")
    assert done["status"] == "completed", done
    # Another service, as another worker or a recovered run would, reads the saved results.
    task = execution.context.task_results["compare"]
    results = harness.services().results
    reader = results.open_result(task.output("comparison"))
    comparison = reader.read_value()
    report = results.open_result(task.output("report")).read_text()
    return reader, comparison, report


def test_version_trims_a_comparison_reply_where_it_becomes_its_text():
    assert_app_version_at_least("1.0.16")


@pytest.mark.parametrize("reply", [
    COMPARISON + "\n",
    " \n" + COMPARISON + "\n\n",
    COMPARISON + "\r\n",
], ids=["line_break_at_its_end", "space_and_line_breaks_at_both_ends", "carriage_return_and_line_break"])
def test_a_pairwise_reply_with_a_line_break_at_its_end_gives_a_completed_comparison_and_its_report(
    harness, comparison_io, reply,
):
    print("Testing a pairwise comparison reply with a line break at its end...")
    reader, comparison, report = _run(harness, ["target-1"], _replies(harness, [reply]))

    # The item keeps the reply's text, without the space around it, and the report of one
    # target is that item's text.
    assert comparison["items"] == [{
        "right_document_id": "target-1", "right_document_name": "target-1.txt", "text": COMPARISON,
    }]
    assert comparison["failed_document_ids"] == []
    assert report == COMPARISON
    assert reader.completeness.status == "complete" and reader.completeness.actual_count == 1

    # One pairwise call, made once: the reply was not asked for again.
    pairwise = [call for call in harness.model_calls if _content(call).startswith(PAIRWISE)]
    assert len(pairwise) == 1

    # The report's file holds the kept report.
    outputs, artifacts, payloads = download_outputs(harness)
    assert len(outputs) == len(artifacts) == 1
    assert payloads["report.md"] == COMPARISON.encode("utf-8")
    print("Test passed!")


def test_several_targets_reduce_into_a_report_without_the_space_around_each_reply(harness, comparison_io):
    print("Testing pairwise and reduction replies with spaces and line breaks at their ends...")
    first = "## target-1.txt\n\nThe first target keeps items 000 to 002."
    second = "## target-2.txt\n\nThe second target keeps items 000 to 002."
    reduced = "# Comparison report\n\nBoth targets keep items 000 to 002.\n\nLAST-REPORT"
    reader, comparison, report = _run(
        harness, ["target-1", "target-2"],
        _replies(harness, [first + "\n", "\n" + second + " \n"], reduction=" \n" + reduced + "\n"),
    )

    assert [(item["right_document_id"], item["text"]) for item in comparison["items"]] == [
        ("target-1", first), ("target-2", second),
    ]
    assert comparison["failed_document_ids"] == []
    assert reader.completeness.status == "complete" and reader.completeness.actual_count == 2
    # The report of several targets is the reduction's text, also without the space around it.
    assert report == reduced

    # The reduction read each target's kept text.
    reductions = [_content(call) for call in harness.model_calls if _content(call).startswith(REDUCTION)]
    assert len(reductions) == 1
    assert f"[target-1.txt]\n{first}\n" in reductions[0] and f"[target-2.txt]\n{second}\n" in reductions[0]
    print("Test passed!")


@pytest.mark.parametrize("stored_name", [
    " target-1.txt",
    "\ttarget-1.txt \n",
], ids=["space_at_its_start", "tab_space_and_line_break_at_its_ends"])
def test_a_target_whose_stored_file_name_has_spaces_at_its_ends_is_compared_under_its_trimmed_name(
    harness, comparison_io, stored_name,
):
    """An upload keeps its file name as sent; the target's analysis names it without the space."""
    print("Testing a target whose stored file name has spaces at its ends...")
    comparison_io["target-1"]["document"]["file_name"] = stored_name
    reader, comparison, report = _run(harness, ["target-1"], _replies(harness, [COMPARISON + "\n"]))

    assert [(item["right_document_id"], item["right_document_name"]) for item in comparison["items"]] == [
        ("target-1", "target-1.txt"),
    ]
    assert report == COMPARISON
    print("Test passed!")


def test_the_saved_comparison_contract_is_unchanged(harness, comparison_io):
    """A saved comparison's item text still has no space at its ends, so saved runs read as before."""
    results_module = importlib.import_module("functions_orchestration_results")
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    reader, comparison, _ = _run(harness, ["target-1"], _replies(harness, [COMPARISON + "\n"]))
    results_module._validate_value("comparison-v1", comparison, reader.completeness, reader._source_snapshots)

    for text in (COMPARISON + "\n", " " + COMPARISON):
        changed = deepcopy(comparison)
        changed["items"][0]["text"] = text
        with pytest.raises(contracts.ResultContractError) as refused:
            results_module._validate_value("comparison-v1", changed, reader.completeness, reader._source_snapshots)
        assert refused.value.code == "result_identity_invalid"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
