#!/usr/bin/env python3
# test_native_audit_evidence_records.py
"""
Functional test for native inspection evidence kept as data, not dumped into the answer.
Version: 1.0.180
Implemented in: 1.0.180

This test ensures that a native inspection answer shows a summary per file and only the facts
the answer cites, with readable values; that every inspected record is kept as the answer
step's records-v1 output native_evidence, whose exact values hash back to the facts; and that
a plan can bind a normal render_file step to that output when a CSV is asked for.

The large contract below has the shape of a saved run 22 presentation inspection (533 facts,
long object values); its text is synthetic.
"""

import hashlib
import json
import sys
from pathlib import Path

import pytest

APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))
sys.path.append(str(Path(__file__).resolve().parent))

# Direct script execution needs path setup before importing the bootstrap-free owners.
from functions_native_audit import (  # noqa: E402
    MAX_CITED_FACTS, NATIVE_EVIDENCE_COLUMNS, NATIVE_EVIDENCE_KIND, NATIVE_EVIDENCE_OUTPUT,
    NativeAuditAnswerError, decode_native_audit_answer, native_audit_contract,
    native_audit_server_texts, native_coverage_text, native_evidence_records, native_value_text,
    render_native_audit,
)
from test_native_audit_reliability import audit_fact, native_inputs, preparation  # noqa: E402
from test_orchestration_dependency_runtime import SETTINGS, binding, compose, runtime  # noqa: E402,F401
from test_support.orchestration_harness_execution import render_step  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_support.workflow_step_preparers import workflow_step_preparers  # noqa: E402


def canonical_sha256(value):
    encoded = json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def presentation_contract(count=533):
    """A contract shaped like a saved slide-deck inspection: many objects with long values."""
    facts = []
    for index in range(count):
        slide = index // 20 + 1
        if index % 4 == 0:
            value = {
                "object_id": index, "type": "picture", "name": f"Picture {index}",
                "alt_text": "", "is_decorative": index % 8 == 0, "position": {"x": 914400, "y": 457200 + index},
                "native_fields": {"descr": {"state": "absent", "value": None}},
                "text": "Synthetic orbit telemetry panel " * 8,
            }
            field, state = "native_object", "present_value"
        elif index % 4 == 1:
            value, field, state = "", "title", "present_empty"
        elif index % 4 == 2:
            value, field, state = None, "description", "absent"
        else:
            value, field, state = f"Shift handover note {index}", "text", "present_value"
        facts.append(audit_fact(
            f"fact-{index}", field, value, state=state,
            location=f"handover.pptx; slide {slide}; shape {index}",
        ))
    return {
        "facts": facts, "files": ["handover.pptx"],
        "inventory_coverage": [{
            "file_name": "handover.pptx", "section": "all", "returned_records_from_start": count,
            "total_records": count, "returned_chain_complete": True, "inventory_complete": True,
        }],
        "citations": ["(Source: handover.pptx, Page: 1) [#native-source]"],
        "limitations": ["Graphics were inspected through stored attributes only."],
    }


def old_table_size(contract):
    """The answer size before 1.0.180: every fact a row whose value was its JSON encoding."""
    return sum(
        len(f"| {fact['location']} | {fact['field']} | {fact['state']} | `{json.dumps(fact['value'])}` |") + 1
        for fact in contract["facts"]
    )


def test_native_evidence_records_version():
    assert_app_version_at_least("1.0.180")


@pytest.mark.parametrize("value, expected", [
    (None, "—"),
    ("", '""'),
    ("  ", '"  "'),
    ("Orbit-1", '"Orbit-1"'),
    (True, "yes"),
    (False, "no"),
    (15000, "15000"),
    (1.18, "1.18"),
    ([], "none"),
    (["a", 2, None], "a, 2, —"),
    ({"object_id": 4, "alt_text": "", "nested_value": {"is_decorative": True}, "skip": None},
     "object id: 4; alt text: ; nested value: (is decorative: yes)"),
])
def test_native_values_are_written_by_type_not_as_json(value, expected):
    assert native_value_text(value) == expected


def test_coverage_text_says_what_was_reviewed():
    complete = {"returned_records_from_start": 94, "total_records": 94, "returned_chain_complete": True}
    assert native_coverage_text(complete) == "94 of 94 records, complete"
    partial = {
        "returned_records_from_start": 50, "total_records": 94, "section": "objects",
        "returned_chain_complete": False, "inventory_complete": False,
    }
    assert native_coverage_text(partial) == (
        "50 of 94 records (objects), incomplete: only the returned records were reviewed; "
        "the extraction did not finish"
    )


def test_answer_shows_a_summary_and_only_cited_facts_within_a_small_bound():
    contract = presentation_contract()
    cited = [fact["id"] for fact in contract["facts"][:15]]
    rendered = render_native_audit(contract, cited)
    # 533 facts and 1 coverage record are summarized and kept, not written out.
    assert "- **handover.pptx**: 533 of 533 records, complete; 533 facts (" in rendered
    summary = [line for line in rendered.split("\n") if line.startswith("- **handover.pptx**")]
    assert summary and summary[0].endswith("533 facts (267 present, 133 present but empty, 133 absent)."), summary
    assert "All 534 evidence records are kept with this answer and can be exported as a CSV file on request." in rendered
    assert rendered.count("\n| handover.pptx;") == 15
    assert "shape 15 |" not in rendered and "shape 14 |" in rendered
    assert "`{" not in rendered and '"object_id"' not in rendered
    assert "object id: 0; type: picture" in rendered
    before = old_table_size(contract)
    assert len(rendered) < before / 20, (len(rendered), before)
    # The most the answer can cite, the longest facts, still stays far below the old table.
    longest = sorted(contract["facts"], key=lambda fact: -len(json.dumps(fact["value"])))[:MAX_CITED_FACTS]
    widest = render_native_audit(contract, [fact["id"] for fact in longest])
    assert len(widest) < before / 4, (len(widest), before)
    # Without citations the section is the summary alone.
    assert "| Location | Field |" not in render_native_audit(contract)


def test_server_texts_cover_every_row_the_answer_could_show():
    contract = presentation_contract(40)
    texts = set(native_audit_server_texts(contract))
    rendered = render_native_audit(contract, [fact["id"] for fact in contract["facts"]])
    for line in rendered.split("\n"):
        if line.startswith("| handover.pptx;"):
            assert line in texts
    assert "## Native file evidence" in texts


def test_every_record_is_kept_and_its_exact_value_hashes_back_to_the_fact():
    contract = presentation_contract()
    records = native_evidence_records(contract)
    assert len(records) == len(contract["facts"]) + 1
    names = [column["name"] for column in NATIVE_EVIDENCE_COLUMNS]
    assert all(list(record) == names for record in records)
    for record, fact in zip(records, contract["facts"]):
        assert record["fact_id"] == fact["id"] and record["file"] == "handover.pptx"
        assert canonical_sha256(json.loads(record["exact_value_json"])) == fact["value_sha256"] == record["value_sha256"]
        assert type(record["value"]) is str
        if type(fact["value"]) is str:
            assert record["value"] == fact["value"]
    coverage = records[-1]
    assert coverage["fact_id"] is None and coverage["field"] == "inventory_coverage"
    assert coverage["value"] == "533 of 533 records, complete"


def test_cited_facts_must_be_known_unique_and_bounded():
    contract = native_audit_contract(native_inputs())
    ids = [fact["id"] for fact in contract["facts"]]
    accepted, rendered = decode_native_audit_answer(
        json.dumps(preparation(contract, cited=ids[:2])), contract, require_answer=True,
    )
    assert accepted["cited_facts"] == ids[:2]
    assert rendered.count("\n| control.xlsx;") == 2
    cases = {
        "native_answer_cited_fact_unknown": ["0" * 24],
        "native_answer_cited_facts_invalid": [ids[0], ids[0]],
        "native_answer_cited_facts_too_many": ids * (MAX_CITED_FACTS // len(ids) + 1),
    }
    for code, cited in cases.items():
        with pytest.raises(NativeAuditAnswerError) as failure:
            decode_native_audit_answer(json.dumps(preparation(contract, cited=cited)), contract, require_answer=True)
        assert failure.value.code in (code, "native_answer_cited_facts_invalid"), (code, failure.value.code)
    with pytest.raises(NativeAuditAnswerError) as failure:
        decode_native_audit_answer(json.dumps(preparation(contract, cited="not-a-list")), contract, require_answer=True)
    assert failure.value.code == "native_answer_cited_facts_invalid"


def normalize(runtime, steps, final_step="answer"):
    """A planner's raw plan through the planner's own path: defaults derived, then validated."""
    raw, _derived = runtime.schema.derive_plan_defaults({"steps": steps, "final_response": binding(final_step)})
    return runtime.schema.normalize_plan(
        raw,
        "conversation-1", "owner", settings=SETTINGS, available_capability_ids=["compose", "render_file"],
        workflow_step_preparers=workflow_step_preparers(),
    )


def evidence_answer(columns=None, *, outputs=None):
    output = {"name": NATIVE_EVIDENCE_OUTPUT, "kind": NATIVE_EVIDENCE_KIND}
    if columns is not None:
        output["columns"] = columns
    return compose("answer", outputs=outputs or [{"name": "answer", "kind": "markdown-v1"}, output])


def test_a_plan_can_export_the_kept_evidence_through_a_normal_render_step(runtime):
    export = render_step("export", "csv", source="answer", output=NATIVE_EVIDENCE_OUTPUT)
    export["arguments"]["options"] = {"columns": [column["name"] for column in NATIVE_EVIDENCE_COLUMNS]}
    plan = normalize(runtime, [evidence_answer(), export])
    answer = next(step for step in plan["steps"] if step["step_id"] == "answer")
    declared = next(output for output in answer["outputs"] if output["name"] == NATIVE_EVIDENCE_OUTPUT)
    assert [column["name"] for column in declared["columns"]] == [column["name"] for column in NATIVE_EVIDENCE_COLUMNS]
    export = next(step for step in plan["steps"] if step["step_id"] == "export")
    assert export["capability_id"] == "render_file"
    assert export["inputs"]["source"]["binding"]["output_name"] == NATIVE_EVIDENCE_OUTPUT


@pytest.mark.parametrize("case", ["other_columns", "evidence_only", "wrong_kind"])
def test_the_evidence_output_keeps_the_server_shape(runtime, case):
    if case == "other_columns":
        step = evidence_answer([{"name": "value", "type": "string"}])
    elif case == "evidence_only":
        step = compose("answer", outputs=[{"name": NATIVE_EVIDENCE_OUTPUT, "kind": NATIVE_EVIDENCE_KIND}])
    else:
        step = compose("answer", outputs=[
            {"name": "answer", "kind": "markdown-v1"}, {"name": NATIVE_EVIDENCE_OUTPUT, "kind": "structured-v1"},
        ])
    with pytest.raises(runtime.schema.PlanValidationError) as failure:
        normalize(runtime, [step])
    assert failure.value.rule == "native_evidence_output_invalid", (failure.value.code, failure.value.rule)
    assert failure.value.feedback["correction"]


def test_compose_may_keep_the_evidence_output_without_declaring_it(runtime):
    step = compose("answer")
    capability = runtime.registry.get_capability("compose")
    allowed = runtime.result_runtime._allowed_task_outputs(step, capability)
    assert allowed == {"answer": "markdown-v1", NATIVE_EVIDENCE_OUTPUT: NATIVE_EVIDENCE_KIND}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
