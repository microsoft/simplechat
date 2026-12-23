#!/usr/bin/env python3
# test_request_coverage_full_turn.py
"""
Functional test for what a whole turn says was checked for its answer.
Version: 1.0.425
Implemented in: 1.0.425

This test ensures, through the saved run, the real document search step and the published reply,
that a failed search gives the finding's note and the server's line once each; that a chat run made
for a saved workflow's task publishes neither, because the task states both; and that a search
reused by a later attempt keeps what its saved record states. The search index and the models are
stand-ins; storage is in memory and the network is blocked.
"""

import importlib
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_contradictions_delivered import _ask, _check_on, _stored_steps, _turn_models  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)
from test_orchestration_held_answer_delivered import _authorize, _claim_retry, _validate  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

QUERY = "newly posted notices"
NOTHING = "No notices were found."
FINDING = "no search, read or call made for this answer completed"
LINES = "What was checked for this answer:"


def _turn(harness, monkeypatch, search, *, optional, replies=None):  # noqa: F811
    _check_on(harness)
    # Nothing here is about a further attempt: a step runs once.
    harness.settings["enable_chat_orchestration_reactive_loop"] = False
    monkeypatch.setitem(sys.modules, "functions_search", SimpleNamespace(hybrid_search=search))
    _ask(harness, "Were any new notices posted? Say so in one line.")
    answer = compose_step(inputs={"updates": {
        "binding": input_binding("look", "prepared"), "allow_partial": False, "optional": optional,
    }})
    answer["arguments"]["knowledge_basis"] = "sources_and_general_knowledge" if optional else "sources"
    models = _turn_models(harness, [NOTHING] * 4, gaps={NOTHING})
    harness.create(
        [{"step_id": "look", "capability_id": "document_search", "title": "Look for notices",
          "arguments": {"query": QUERY}, "optional": optional}, answer],
        replies=replies(models) if replies else [models] * 20, final_response=input_binding("prepare", "answer"),
    )
    return models


def _refused(*_args, **_kwargs):
    raise ValueError("PRIVATE_INDEX_TEXT")


def _reply(harness):  # noqa: F811
    saved = harness.read()
    assert saved["status"] == "completed", (saved.get("failure"), saved.get("execution_steps"))
    return harness.assistant_messages()[-1]["content"]


def test_a_chat_turn_whose_search_failed_is_delivered_with_the_note_and_the_line_once(harness, monkeypatch):  # noqa: F811
    _turn(harness, monkeypatch, _refused, optional=True)
    harness.prepare().execute()
    content = _reply(harness)
    assert content.startswith(NOTHING) and "PRIVATE_INDEX_TEXT" not in content
    assert content.count(FINDING) == 1 and content.count(LINES) == 1
    assert f'- Not checked. Document search "{QUERY}".' in content


def test_the_chat_run_of_a_workflows_task_leaves_both_to_the_task(harness, monkeypatch):  # noqa: F811
    """Its reply is the task's saved output, and the task writes the note and the lines itself."""
    _turn(harness, monkeypatch, _refused, optional=True)
    harness.run_store.update_orchestration_run(
        "run-1", "owner", {"workflow_execution": {"run_id": "workflow-run", "task_id": "task"}},
        conversation_id="conversation-1",
    )
    harness.prepare().execute()
    assert _reply(harness) == NOTHING
    # The finding is still on the run's own record.
    report = next(row for row in _stored_steps(harness) if row["step_id"] == "prepare")["task_completeness"]
    (claims,) = [item for item in report["requirements"] if item["id"] == "claims_hold"]
    assert claims["status"] == "unsupported" and FINDING in claims["shown"]


def test_a_search_a_later_attempt_reuses_keeps_what_its_record_states(harness, monkeypatch):  # noqa: F811
    asked = []

    def nothing(query, *_args, **_kwargs):
        asked.append(query)
        return []

    models = _turn(harness, monkeypatch, nothing, optional=False, replies=lambda models: [RuntimeError("FIXTURE_FAILURE")])
    execution = harness.prepare()
    execution.execute()
    failed = harness.read()
    assert failed["status"] == "failed" and len(asked) == 1
    child = harness.recovery.prepare_retry(
        "run-1", "owner",
        {"conversation_id": "conversation-1", "submission_id": "again", "expected_version": failed["recovery_version"]},
        authorize=_authorize(harness), message_container=harness.messages, validate=_validate(harness, execution),
    )
    harness.replies = [models] * 20
    _claim_retry(harness, child).execute()
    assert len(asked) == 1, "the search was not made again"
    content = harness.assistant_messages()[-1]["content"]
    assert content.startswith(NOTHING) and FINDING not in content
    assert f'- Searched: nothing returned. Document search "{QUERY}".' in content


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
