#!/usr/bin/env python3
# test_held_answer_keeps_its_coverage.py
"""
Functional test for what a held answer says was checked when it is delivered later.
Version: 1.0.419
Implemented in: 1.0.414

An answer that states a gap may be held while the turn gathers again. When no next attempt can run,
the last attempt is given that answer without running a step or asking a model. This test ensures,
through a saved workflow task's own chat run, that the task still gets what the answer's search came
to, and the finding that nothing it relied on was read. The search index and the models are
stand-ins; storage is in memory and the network is blocked.
"""

import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_follow_without_a_person import (  # noqa: E402,F401 (fixtures)
    FIRST, GAP, attempts, follow, gathers, harness, held, initialized_application, plan_reply, refuse, run_task,
    workflow_harness,
)
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

FINDING = "no search, read or call made for this answer completed"


def _nothing(*_args, **_kwargs):
    return []


def _fails(*_args, **_kwargs):
    raise ValueError("PRIVATE_INDEX_TEXT")


@pytest.mark.parametrize("search, outcome, states_finding", [
    (_nothing, "not_found", False), (_fails, "failed", True),
])
def test_a_held_answer_given_late_keeps_what_its_search_came_to(
    held, follow, monkeypatch, search, outcome, states_finding,  # noqa: F811
):
    monkeypatch.setitem(sys.modules, "functions_search", SimpleNamespace(hybrid_search=search))
    look = {
        "step_id": "look", "capability_id": "document_search", "title": "Look for the notice",
        "arguments": {"query": "new notice"}, "optional": True,
    }
    answer = compose_step(inputs={"updates": {
        "binding": input_binding("look", "prepared"), "allow_partial": False, "optional": True,
    }})
    answer["arguments"]["knowledge_basis"] = "sources_and_general_knowledge"
    # A finding asks the answer to correct itself once, before it is held. The late delivery asks nothing.
    correction = [json.dumps({"candidate": GAP})] if states_finding else []
    held.replies = [plan_reply(look, answer), GAP, *correction]
    refuse(follow, monkeypatch)
    result = run_task(held)
    line = attempts(held, FIRST)
    (prepare,) = [row for row in line[0]["execution_steps"] if row["step_id"] == "prepare"]
    assert prepare["failure"]["code"] == "answer_states_gap" and "held_result" in prepare
    assert len(line) == 3 and line[-1]["status"] == "completed" and held.replies == []
    # The plan, the answer and its correction, each asked for once.
    assert len(held.model_calls) == 2 + len(correction)
    assert result["reply"].startswith(GAP) and "PRIVATE_INDEX_TEXT" not in str(result)
    (entry,) = result["answer_inputs"]
    assert (entry["input"], entry["outcome"]) == ("updates", outcome)
    shown = [item["shown"] for report in result.get("absence_reports") or () for item in report["requirements"]]
    assert [FINDING in text for text in shown] == ([True] if states_finding else [])
    assert FINDING not in result["reply"], "the task states the finding, once"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
