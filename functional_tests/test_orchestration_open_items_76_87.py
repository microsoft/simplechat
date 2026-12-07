#!/usr/bin/env python3
# test_orchestration_open_items_76_87.py
"""
Functional test for two open items of the orchestration loop proposal.
Version: 1.0.3
Implemented in: 1.0.3

This test ensures that a question whose plan the person approved by hand says its run
started and how it ended (item 76), and that a text-reading step reads the documents it
can read and reports the spreadsheets it was given beside them (item 87).
"""
import importlib
import os
import sys

from azure.core import MatchConditions

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401

planning = importlib.import_module("functions_orchestration_planning")


# Item 76 ------------------------------------------------------------------------------


def _source(*parts):
    """The text of a file of the application, read and closed."""
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


def _question_state(harness, status, **updates):
    question = harness.messages.read_item("user-turn-1", "conversation-1")
    question.setdefault("metadata", {})["orchestration_turn_id"] = "turn-1"
    question["metadata"][planning.PLANNING_METADATA] = {
        "version": 1, "conversation_id": "conversation-1", "turn_id": "turn-1",
        "submission_id": "submission-1", "claim_id": "claim-1", "status": status,
        "question_hash": planning._hash(question["content"]), "input_fingerprint": "fingerprint",
        "request": {}, "revision": 0, "run_id": "run-1",
        "updated_at": "2026-12-03T00:00:00+00:00", "lease_until": "2026-12-03T00:01:30+00:00",
        **updates,
    }
    harness.messages.replace_item(
        item=question["id"], body=question, etag=question["_etag"],
        match_condition=MatchConditions.IfNotModified,
    )


def _saved_state(harness):
    return harness.messages.read_item("user-turn-1", "conversation-1")["metadata"][planning.PLANNING_METADATA]


def _started(harness, message_id="user-turn-1", turn_id="turn-1"):
    return planning.mark_planning_run_started(harness.messages, "conversation-1", message_id, turn_id)


def test_a_question_approved_by_hand_follows_its_run(harness):
    print("Testing the saved status of a question whose plan was approved by hand...")
    _question_state(harness, "awaiting_review")
    # Before its run starts, the end of a run says nothing on a question waiting for review.
    assert planning.settle_planning_attempt(
        harness.messages, "conversation-1", "user-turn-1", "turn-1", "completed",
    ) is None
    marked = _started(harness)
    assert (marked["status"], marked["run_started"]) == ("running", True)
    # Saying it twice writes nothing.
    version = harness.messages.read_item("user-turn-1", "conversation-1")["_etag"]
    assert _started(harness) is None
    assert harness.messages.read_item("user-turn-1", "conversation-1")["_etag"] == version
    # The run's end is then settled on the question, as for a plan the server started.
    settled = planning.settle_planning_attempt(
        harness.messages, "conversation-1", "user-turn-1", "turn-1", "failed", error="The file was not created.",
    )
    assert settled["status"] == "failed" and _saved_state(harness)["error"] == "The file was not created."
    assert planning.settle_planning_attempt(
        harness.messages, "conversation-1", "user-turn-1", "turn-1", "completed",
    )["status"] == "completed"

    # Only a question that is waiting for review is marked.
    for status in ("planning", "awaiting_clarification", "running", "completed", "failed", "cancelled"):
        _question_state(harness, status)
        assert _started(harness) is None and _saved_state(harness)["status"] == status
    # A question that cannot be read, or belongs to another turn, never fails the run.
    assert _started(harness, message_id="missing") is None
    assert _started(harness, turn_id="another-turn") is None
    assert _started(harness, message_id=None) is None

    source = _source("route_backend_orchestration.py")
    body = source[source.index("def _prepare_execution_stream("):source.index("def _authorized_document_ids(")]
    assert "mark_planning_run_started(" in body
    print("Test passed!")


# Item 87 ------------------------------------------------------------------------------


def test_a_text_reading_step_reads_what_it_can_and_reports_the_rest():
    print("Testing a text-reading step that was given spreadsheets beside documents...")
    import functions_orchestration_adapters as adapters
    from functions_orchestration_result_contracts import ResultContractError

    authorized = adapters.AUTHORIZATION_STATUS_AUTHORIZED

    def source(document_id, kind, name):
        return {"document_id": document_id, "authorization_status": authorized, "source_kind": kind, "file_name": name}

    manifest = [
        source("a", "narrative", "Policy.docx"), source("b", "tabular", "Ledger.xlsx"),
        source("c", "narrative", "Memo.pdf"), source("d", "unsupported", "Archive.zip"),
    ]
    ids = ["a", "b", "c", "d"]
    kept, kept_ids, limitation = adapters._readable_narrative_sources(manifest, ids)
    assert kept_ids == ["a", "c"] and [item["document_id"] for item in kept] == ["a", "c"]
    assert limitation == (
        "2 of the 4 sources given to this step are spreadsheets or files that cannot be read as text. "
        "They were not read: Ledger.xlsx; Archive.zip."
    )
    # Every source readable: nothing to report, and the same manifest goes on.
    whole = [manifest[0], manifest[2]]
    assert adapters._readable_narrative_sources(whole, ["a", "c"]) == (whole, ["a", "c"], None)

    def refused(*args, **options):
        try:
            adapters._readable_narrative_sources(*args, **options)
        except ResultContractError as error:
            return error
        raise AssertionError("The step was not refused.")

    # Nothing it can read, or without the document a comparison starts from: refused as before,
    # and the failure still tells the planner the same plan repeats it.
    nothing = refused([manifest[1], manifest[3]], ["b", "d"])
    assert nothing.code == "result_native_compute_required"
    assert adapters._narrative_sources_failure(nothing)["failure"]["code"] == "narrative_sources_required"
    assert refused(manifest, ids, required=("b",)).code == "result_native_compute_required"
    kept, kept_ids, limitation = adapters._readable_narrative_sources(manifest, ids, required=("a",))
    assert kept_ids == ["a", "c"] and "Ledger.xlsx" in limitation
    # A source the person may not read is never passed over as one that cannot be read.
    denied = [{**manifest[0], "authorization_status": "denied"}, manifest[1]]
    try:
        adapters._readable_narrative_sources(denied, ["a", "b"])
        raise AssertionError("An unauthorized source was passed over.")
    except PermissionError:
        pass
    # Many unread sources are counted, and only the first are named.
    many = [source("a", "narrative", "Policy.docx")] + [
        source(f"t{index}", "tabular", f"Table {index}.csv") for index in range(30)
    ]
    limitation = adapters._readable_narrative_sources(many, [item["document_id"] for item in many])[2]
    assert limitation.startswith("30 of the 31 sources") and limitation.endswith("; and 10 more.")

    body = _source("functions_orchestration_adapters.py")
    analyze = body[body.index("def run_document_analyze("):body.index("def run_document_compare(")]
    assert "selection_limitations = (*selection_limitations, unread_limitation)" in analyze
    compare = body[body.index("def run_document_compare("):]
    assert "required=(left_id,)" in compare and "'limitations': [*(result.get('limitations') or ()), unread_limitation]" in compare
    print("Test passed!")


if __name__ == "__main__":
    success = True
    try:
        test_a_text_reading_step_reads_what_it_can_and_reports_the_rest()
    except Exception as error:
        print(f"Test failed: {error}")
        import traceback
        traceback.print_exc()
        success = False
    sys.exit(0 if success else 1)
