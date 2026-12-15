#!/usr/bin/env python3
# test_orchestration_typed_choice_saved_plans.py
"""
Functional test for the accepted-choice rule on run 24's saved plans.
Version: 1.0.231
Implemented in: 1.0.231

This test ensures that the plans run 24 saved after a person chose "Use <their saved workflow>"
are judged as the fix intends, before and after it. The fixtures are scrubbed from the saved runs
(read-only): the capability of each step, its argument shape, the workflow it names, its stated
delivery and how many selected sources it reads. Documents are doc-1..n and the workflow handle is
renamed; no names, ids or document text are kept.

- ARMY-10 turn 1 proposed a new workflow, named no workflow in its answer, read none of its ten
  selected sources and said its work was for later. It was admitted. It is now refused, and the
  finding names the accepted value and each failed condition.
- FAA-10, TRIB-10 and TRE-15 (all four attempts) answered now from the named workflow and read
  every selected source. They are admitted, before and after.

The saved answers held only the label text, which is the defect; the typed value here is the one
the answer route now makes for that option.
"""

import importlib
from copy import deepcopy

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_support.versioning import assert_app_version_at_least


HANDLE = "saved-review-1"


def _docs(count, start=1):
    return [f"doc-{index}" for index in range(start, start + count)]


def _planning(document_ids):
    return {
        "catalog": {"workflows": [{"handle": HANDLE, "name": "Saved review", "enabled": True, "durable": True}]},
        "handles": {"workflows": {HANDLE: {"id": "workflow-record-1", "document_ids": list(document_ids)}}},
    }


def _compose(workflows=(), reads=()):
    """The answer step; ``reads`` are the steps whose results it is given."""
    arguments = {"instruction": "Answer.", "knowledge_basis": "sources"}
    if workflows:
        arguments["workflows"] = list(workflows)
    return {"step_id": "answer", "capability_id": "compose", "arguments": arguments, "inputs": {},
            "depends_on": list(reads)}


def _reader(step_id, capability_id, document_ids):
    return {"step_id": step_id, "capability_id": capability_id,
            "arguments": {"document_ids": list(document_ids)}, "inputs": {}}


# The saved plans, scrubbed. Each: selected sources, steps, stated delivery.
SAVED = {
    "ARMY-10": {
        "selected": _docs(10),
        "workflow_reads": [],
        "steps": [
            {"step_id": "propose", "capability_id": "workflow_propose",
             "arguments": {"blueprint": {"name": "Review", "tasks": []}, "relation": {"kind": "new"}}, "inputs": {}},
            _compose(),
        ],
        "delivery": "later_or_unattended",
    },
    "FAA-10": {
        "selected": _docs(8),
        "workflow_reads": _docs(8),
        "steps": [
            _reader("read_documents", "document_analyze", _docs(2)),
            _reader("read_tables_1", "tabular_analyze", _docs(3, 3)),
            _reader("read_tables_2", "tabular_analyze", _docs(3, 6)),
            _compose([HANDLE], ["read_documents", "read_tables_1", "read_tables_2"]),
        ],
        "delivery": "now",
    },
    "TRIB-10": {
        "selected": _docs(19),
        "workflow_reads": _docs(19),
        "steps": [_reader("act", "action_invoke", _docs(19)), _compose([HANDLE], ["act"])],
        "delivery": "now",
    },
    "TRE-15": {
        "selected": _docs(11),
        "workflow_reads": _docs(11),
        "steps": [
            _reader("read_documents", "document_analyze", _docs(3)),
            _reader("read_tables_1", "tabular_analyze", _docs(4, 4)),
            _reader("read_tables_2", "tabular_analyze", _docs(4, 8)),
            _compose([HANDLE], ["read_documents", "read_tables_1", "read_tables_2"]),
        ],
        "delivery": "now",
    },
}
# TRE-15 turn 1 made four attempts; all four plans were alike.
ATTEMPTS = {"ARMY-10": 1, "FAA-10": 1, "TRIB-10": 1, "TRE-15": 4}
ACCEPTED = [{
    "elicitation_id": "ask_1", "reason": "workflow_choice", "field": "workflow_choice",
    "values": [{"kind": "saved_workflow", "workflow": HANDLE}], "not_chosen": [{"kind": "create_workflow"}],
}]


@pytest.fixture
def schema(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_schema")


def _check(schema, case, *, accepted):
    saved = SAVED[case]
    plan = {"intent": {"summary": "Review.", "delivery": saved["delivery"]}, "steps": deepcopy(saved["steps"])}
    # ARMY-10 was admitted after the planner was told which selected sources it left unread.
    return schema.validate_plan_requirements(
        plan, {"document_ids": list(saved["selected"])}, unused_sources_stand=True,
        workflow_planning=_planning(saved["workflow_reads"]), accepted_choices=deepcopy(accepted),
    )


def test_version_includes_typed_choices():
    assert_app_version_at_least("1.0.231")


@pytest.mark.parametrize("case", sorted(SAVED))
def test_before_the_fix_every_saved_plan_was_admitted(schema, case):
    for _attempt in range(ATTEMPTS[case]):
        assert _check(schema, case, accepted=None)


def test_army_10_is_refused_with_the_accepted_value_and_each_failed_condition(schema):
    with pytest.raises(schema.PlanValidationError) as caught:
        _check(schema, "ARMY-10", accepted=ACCEPTED)
    error = caught.value
    assert error.rule == "accepted_choice_contradicted"
    findings = error.feedback["accepted_choices_contradicted"]
    assert [(finding["condition"], finding["steps"]) for finding in findings] == [
        ("work_run_later_or_unattended", ["propose"]),
        ("delivery_later_or_unattended", []),
        ("chosen_workflow_not_named", []),
    ]
    for finding in findings:
        assert finding["accepted"] == {"kind": "saved_workflow", "workflow": HANDLE}
        assert finding["field"] == "workflow_choice"


@pytest.mark.parametrize("case", ["FAA-10", "TRIB-10", "TRE-15"])
def test_the_plans_that_kept_the_answer_are_admitted_unchanged(schema, case):
    for _attempt in range(ATTEMPTS[case]):
        plan = _check(schema, case, accepted=ACCEPTED)
        assert [step["step_id"] for step in plan["steps"]] == [step["step_id"] for step in SAVED[case]["steps"]]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
