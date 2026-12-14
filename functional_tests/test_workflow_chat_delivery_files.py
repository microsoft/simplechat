#!/usr/bin/env python3
# test_workflow_chat_delivery_files.py
"""
Functional test for the files a chat-started workflow run delivers back to its chat.
Version: 1.0.211
Implemented in: 1.0.210

This test ensures that the message a run posts back into the chat that asked carries the public
cards of the files the run made (each naming the run's own conversation, where the file is) and
chat's "Not delivered" line for each file it could not make; that a failed or cancelled run reports
every file task as not delivered; that a run without file tasks posts exactly what it did before;
and that with results in chat off only the status note is posted, with no cards.

The worker and the delivery contract are real; storage, models and notices are the in-memory
fakes in ``test_support/workflow_chat_delivery_fakes.py``.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "application" / "single_app", ROOT / "functional_tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import functions_workflow_chat_delivery_worker as worker  # noqa: E402
from test_support.workflow_chat_delivery_fakes import (  # noqa: E402
    COMPOSED_REPLY,
    make_run,
    make_workflow,
    make_world,
)
from test_workflow_chat_delivery_worker import DISCLOSURE, LABEL, deliver, note_content  # noqa: E402
from functions_workflow_chat_delivery import KIND_FAILED, KIND_STATUS, REASON_RESULTS_OFF  # noqa: E402


FILE_TASKS = [
    {"id": "tracker-file", "name": "Tracker", "file_output": {
        "deliverable": {"id": "tracker", "description": "Project tracker"},
        "output_format": "csv", "profile": "exact_tabular_records_v1",
    }},
    {"id": "memo-file", "name": "Memo", "file_output": {
        "deliverable": {"id": "memo", "description": "Findings memo"},
        "output_format": "docx", "profile": "prepared_report_v1",
    }},
]
CARD = {
    "conversation_id": "run-conversation", "artifact_message_id": "file-1", "file_name": "Project_tracker.csv",
    "output_format": "csv", "source_kind": "workflow_saved_output",
}
OUTCOMES = [
    {"task_id": "tracker-file", "deliverable": {"id": "tracker", "description": "Project tracker"},
     "output_format": "csv", "state": "delivered", "card": CARD},
    {"task_id": "memo-file", "deliverable": {"id": "memo", "description": "Findings memo"},
     "output_format": "docx", "state": "not_delivered", "reason": "render_refused:layout_overflow"},
]
MEMO_NOT_DELIVERED = "Delivery notes:\n- Not delivered: Findings memo. Its content could not be made into this format."


def _world(run, **kwargs):
    world = make_world(run=run, **kwargs)
    world.workflows.put(make_workflow(tasks=FILE_TASKS))
    return world


def test_a_finished_run_posts_its_cards_and_not_delivered_lines():
    world = _world(make_run(deliverable_outcomes=OUTCOMES))

    assert deliver(world) == worker.OUTCOME_DELIVERED
    message = world.delivery_messages()[0]
    assert message["content"] == f"{LABEL}\n\n{COMPOSED_REPLY}\n\n{DISCLOSURE}\n\n{MEMO_NOT_DELIVERED}"
    assert message["metadata"]["generated_analysis_artifacts"] == [CARD]


def test_a_failed_run_reports_every_file_as_not_delivered():
    world = _world(make_run(status="failed"), state="failed")

    assert deliver(world) == worker.OUTCOME_DELIVERED
    message = world.delivery_messages()[0]
    expected = (
        "Delivery notes:\n- Not delivered: Project tracker. The run ended before it was made."
        "\n- Not delivered: Findings memo. The run ended before it was made."
    )
    assert message["content"] == f"{note_content(KIND_FAILED, reason_code='failed')}\n\n{expected}"
    assert "generated_analysis_artifacts" not in message["metadata"]


def test_a_run_without_file_tasks_posts_what_it_always_did():
    world = make_world()

    assert deliver(world) == worker.OUTCOME_DELIVERED
    message = world.delivery_messages()[0]
    assert message["content"] == f"{LABEL}\n\n{COMPOSED_REPLY}\n\n{DISCLOSURE}"
    assert "generated_analysis_artifacts" not in message["metadata"]


def test_results_off_posts_only_the_status_note():
    world = _world(make_run(deliverable_outcomes=OUTCOMES))
    world.gates.results = False

    assert deliver(world) == worker.OUTCOME_DELIVERED
    message = world.delivery_messages()[0]
    assert message["content"] == note_content(KIND_STATUS)
    assert world.record()["outcome_reason"] == REASON_RESULTS_OFF
    assert "generated_analysis_artifacts" not in message["metadata"]
