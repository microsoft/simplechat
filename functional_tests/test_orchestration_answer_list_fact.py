# test_orchestration_answer_list_fact.py
#!/usr/bin/env python3
"""
Functional test for the earlier answer's list as a fact for the planner.
Version: 1.0.224
Implemented in: 1.0.224

A follow-up such as "start with the first five" points at a list an earlier answer showed. This
test ensures that each offered earlier result says which shown answers read it
(``read_by_shown_answers``), so the planner can bind the list instead of asking for its items;
that a result no answer read carries no such fact; that the fact survives the details budget;
and that the planner contract describes it.
"""

import importlib
import os
import sys
from types import SimpleNamespace

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402,F401
from test_support.versioning import assert_app_version_at_least  # noqa: E402


class _Output:
    def __init__(self, value):
        self.value = value
        self.output_name = value["output_name"]

    def to_dict(self):
        return self.value


class _Task:
    def __init__(self, value):
        self.outputs = [_Output(item) for item in value["outputs"]]


def _final(value):
    return SimpleNamespace(producer=SimpleNamespace(step_id=value["step"]))


def _reference(tag, output_name="records"):
    return {"tag": tag, "output_name": output_name}


def _answer_run(created_at, message_id, *, inputs, tasks, aliases=None, status="completed"):
    return {
        "created_at": created_at, "status": status, "assistant_message_id": message_id,
        "final_response": {"step": "answer"},
        "plan": {"steps": [
            {"step_id": "rank", "arguments": {}, "inputs": {}},
            {"step_id": "answer", "capability_id": "compose", "arguments": {}, "inputs": inputs},
        ]},
        "task_results": tasks, "result_aliases": aliases or {},
    }


def _patched(monkeypatch):
    services = importlib.import_module("functions_orchestration_services")
    monkeypatch.setattr(services.TaskResult, "from_dict", staticmethod(_Task))
    monkeypatch.setattr(services.ResultRef, "from_dict", staticmethod(_final))
    return services


def test_a_result_the_shown_answer_read_names_that_answer(monkeypatch):
    print("Testing read_by_shown_answers...")
    assert_app_version_at_least("1.0.224")
    services = _patched(monkeypatch)
    ranked = _reference("ranked")
    unread = _reference("unread", "notes")
    first = _answer_run(
        "2026-12-14T12:00:00", "message-turn-1",
        inputs={"ranked": {"binding": {"step_id": "rank", "output_name": "records"}}},
        tasks={"rank": {"outputs": [ranked, unread]}},
    )
    # A later turn whose answer read the same result again, as an earlier result.
    second = _answer_run(
        "2026-12-14T12:05:00", "message-turn-2",
        inputs={"prior": {"binding": {"existing_result": "saved_ranked"}}},
        tasks={}, aliases={"saved_ranked": ranked},
    )
    # A turn that did not complete names no answer.
    failed = _answer_run(
        "2026-12-14T12:10:00", "message-turn-3",
        inputs={"prior": {"binding": {"existing_result": "saved_ranked"}}},
        tasks={}, aliases={"saved_ranked": ranked}, status="failed",
    )
    found = services.shown_answer_inputs([failed, second, first])
    digest = services.canonical_digest
    assert found == {digest(ranked): ["message-turn-1", "message-turn-2"]}, found
    assert digest(unread) not in found
    print("Test passed!")


def test_the_fact_is_bounded_and_kept_when_details_are_cut(monkeypatch):
    print("Testing the bound and the details budget...")
    services = _patched(monkeypatch)
    ranked = _reference("ranked")
    runs = [
        _answer_run(
            f"2026-12-14T12:{minute:02d}:00", f"message-{minute}",
            inputs={"ranked": {"binding": {"step_id": "rank", "output_name": "records"}}},
            tasks={"rank": {"outputs": [ranked]}},
        )
        for minute in range(6)
    ]
    found = services.shown_answer_inputs(runs)[services.canonical_digest(ranked)]
    assert found == [f"message-{minute}" for minute in range(2, 6)], found
    detail = {
        "produced_by": "tabular_analyze", "output_name": "records", "item_count": 19,
        "read_by_shown_answers": found, "question": "x" * (services.RESULT_DETAILS_MAX_BYTES + 1),
    }
    bounded = services._bounded_result_details({"saved_ranked": detail})["saved_ranked"]
    assert bounded["details_not_listed"] is True
    assert bounded["read_by_shown_answers"] == found
    print("Test passed!")


def test_the_planner_contract_describes_the_fact():
    print("Testing the planner contract...")
    planner = importlib.import_module("functions_orchestration_planner")
    assert "read_by_shown_answers" in planner.PLANNER_SYSTEM_PROMPT
    assert "Every elicitation gives clarification_context.reason" in planner.PLANNER_SYSTEM_PROMPT
    print("Test passed!")
