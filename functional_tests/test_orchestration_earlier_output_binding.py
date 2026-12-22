#!/usr/bin/env python3
# test_orchestration_earlier_output_binding.py
"""
Functional test for earlier outputs kept, described and bound by a later turn.
Version: 1.0.230
Implemented in: 1.0.230

This test ensures that every registry capability has a row in the shown-output table and every
tool render type has a kind; that a completed step's map, chart, operation, image and file are
read from typed results only; that the step record and the turn ledger name each output and the
results it was made from (with the ledger's ``artifact`` field, never counted as told); that the
planner's facts about an offered earlier result name its maker, its outputs, its lineage and the
files rendered from it, and keep them when the details are compacted; and that the plan rule
``earlier_output_not_bound`` refuses a step that uses the maker of an offered earlier output and
reads neither it nor a result it was made from, admits one that does (directly, through a plan
step, or through the lineage), and leaves alone a different maker, an image or a file step.
"""

import ast
import json
import os
import re
import sys
from types import SimpleNamespace

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(os.path.dirname(TESTS_DIR), "application", "single_app")
sys.path.append(TESTS_DIR)
sys.path.insert(0, APP_DIR)

from test_support.earlier_outputs import build_runs, reference  # noqa: E402

import functions_orchestration_context as context_module  # noqa: E402
import functions_orchestration_executor as executor  # noqa: E402
import functions_orchestration_schema as schema  # noqa: E402
import functions_orchestration_services as services  # noqa: E402
import functions_orchestration_shown_outputs as shown  # noqa: E402
from functions_orchestration_registry import CAPABILITY_REGISTRY, CAPABILITY_RENDER_FILE  # noqa: E402
from functions_orchestration_turn_ledger import TurnLedger  # noqa: E402

MAP = {"render_type": "azure_maps_openlayers", "map_payload": {"markers": [{"label": "a"}]}}


# --- the table -------------------------------------------------------------------------------

def test_every_registry_capability_has_a_row():
    # Render is built apart from the table because it reads the export catalog.
    registry = {item["id"] for item in CAPABILITY_REGISTRY} | {CAPABILITY_RENDER_FILE}
    assert registry == set(shown.CAPABILITY_SHOWN_OUTPUTS)


def test_every_tool_render_type_has_a_kind():
    found = set()
    for root, _dirs, files in os.walk(APP_DIR):
        for name in files:
            if not name.endswith(".py"):
                continue
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                text = handle.read()
            if "_RENDER_TYPE" not in text:
                continue
            for node in ast.walk(ast.parse(text)):
                if (
                    isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id.endswith("_RENDER_TYPE")
                    and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
                ):
                    found.add(node.value.value)
    assert found, "No render type constant was found; the scan is broken."
    assert found <= set(shown.RENDER_TYPE_KINDS), sorted(found - set(shown.RENDER_TYPE_KINDS))


def test_a_scene_list_is_shown_but_never_holds_a_later_search():
    listed = {"function_result": {"success": True, "render_type": "imagery_search_results", "scenes": []}}
    drawn = {"function_result": {"success": True, "render_type": "azure_maps_openlayers", "map_payload": {}}}
    step = {"step_id": "s1", "capability_id": "agent_invoke"}
    assert shown.step_shown_outputs(step, {"citations": [listed, listed]}) == []
    assert [entry["kind"] for entry in shown.step_shown_outputs(step, {"citations": [listed, drawn]})] == ["map"]


def test_rows_name_their_maker_and_how_a_later_turn_is_held():
    for capability, row in shown.CAPABILITY_SHOWN_OUTPUTS.items():
        if row is None:
            continue
        assert row["later_change"] in (shown.LATER_CHANGE_BIND, shown.LATER_CHANGE_FACTS), capability
        assert row["reader"] in ("tool_results", "image", "file"), capability


# --- reading a step's outputs ----------------------------------------------------------------

def _action(step_id="draw", action_ref="action-maps", inputs=None):
    return {
        "step_id": step_id, "capability_id": "action_invoke", "enabled": True,
        "arguments": {"action_ref": action_ref, "task": "Do the work."}, "inputs": inputs or {},
    }


def test_a_map_a_shared_map_change_a_chart_and_an_operation_are_read_from_typed_results():
    chart = {"chart_markdown": "```simplechart\n{\"type\": \"bar\", \"data\": {\"labels\": [\"a\"], \"datasets\": [{\"label\": \"n\", \"data\": [1]}]}}\n```"}
    result = {
        "citations": [
            {"function_result": MAP},
            {"function_result": json.dumps({"render_type": "shared_map_change", "shared_map": {"map_id": "m"}})},
            {"function_result": {"rows": [1, 2]}},
            {"function_result": "A map, said in words, is not a map."},
        ],
        "operation_receipts": [{"operation": "draft_created"}],
    }
    outputs = shown.step_shown_outputs(_action(), result)
    assert [item["kind"] for item in outputs] == ["map", "shared_map", "operation"]
    assert [item["key"] for item in outputs] == ["draw/1", "draw/2", "draw/3"]
    assert all(re.fullmatch(r"[a-f0-9]{64}", item["digest"]) for item in outputs)
    # The same typed result read again has the same digest.
    assert shown.step_shown_outputs(_action(), result) == outputs
    charted = shown.step_shown_outputs(_action(), {"citations": [{"function_result": chart}]})
    assert [item["kind"] for item in charted] == ["chart"]


def test_an_image_and_a_file_are_read_from_their_results():
    image = reference("run-1", "picture", "generate_image", "image", "image-asset-v1")
    task = SimpleNamespace(outputs=(image,))
    outputs = shown.step_shown_outputs({"step_id": "picture", "capability_id": "generate_image"}, {"task_result": task})
    assert [item["kind"] for item in outputs] == ["image"]
    files = shown.step_shown_outputs(
        {"step_id": "export", "capability_id": "render_file"},
        {"artifacts": [{"output_id": "out-1", "output_format": "pptx"}]},
    )
    assert [item["kind"] for item in files] == ["file"]


def test_a_step_that_shows_nothing_records_nothing():
    assert shown.step_shown_outputs({"step_id": "s", "capability_id": "compose"}, {"citations": [{"function_result": MAP}]}) == []
    assert shown.step_shown_outputs(_action(), {"citations": [{"function_result": {"rows": []}}]}) == []


def test_the_step_record_keeps_the_outputs_of_a_completed_step_only():
    step = {**_action(), "role": "gather"}
    result = {"citations": [{"function_result": MAP}], "summary": "Drew it."}
    record = executor._step_record(SimpleNamespace(run_id="run-1"), step, 0, "completed", result, None, None, 0)
    assert [item["kind"] for item in record["shown_outputs"]] == ["map"]
    failed = executor._step_record(SimpleNamespace(run_id="run-1"), step, 0, "failed", result, None, None, 0)
    assert "shown_outputs" not in failed


# --- the turn ledger -------------------------------------------------------------------------

def test_the_turn_ledger_names_each_output_and_what_it_was_made_from():
    earlier = reference("run-0", "read", "document_analyze", "report", "markdown-v1")
    alias = shown.result_alias(earlier)
    step = _action(inputs={
        "geometry": {"binding": {"existing_result": alias}},
        "notes": {"binding": {"step_id": "gather", "output_name": "prepared"}},
    })
    ledger = TurnLedger()
    context = SimpleNamespace(run_id="run-1", turn_ledger=ledger, result_aliases={alias: earlier})
    record = {"step_id": "draw", "status": "completed", "shown_outputs": shown.step_shown_outputs(
        step, {"citations": [{"function_result": MAP}]},
    )}
    place = {"run_id": "run-1", "step_id": "draw", "capability_id": "action_invoke"}
    executor._record_shown_outputs(context, step, record, place)
    entries = ledger.entries()
    made = [entry for entry in entries if entry.get("code") == "output_made"]
    made_from = [entry for entry in entries if entry.get("code") == "output_made_from"]
    assert len(made) == 1 and made[0]["artifact"]["kind"] == "map" and made[0]["artifact"]["key"] == "draw/1"
    assert {(entry["producer_run_id"], entry["producer_step_id"]) for entry in made_from} == {
        ("run-0", "read"), ("run-1", "gather"),
    }
    assert all("unrecorded" not in entry for entry in entries)
    summary = ledger.summary()
    assert summary["output_count"] == 1
    assert summary["observation_count"] == 0 and summary["finding_count"] == 0


# --- the planner's facts ---------------------------------------------------------------------

TURNS = [
    {"turn": 1, "steps": [
        {"step_id": "read", "capability_id": "document_analyze", "arguments": {}, "inputs": {},
         "outputs": [["report", "markdown-v1"]]},
    ]},
    {"turn": 2, "steps": [
        {"step_id": "draw", "capability_id": "action_invoke",
         "arguments": {"action_ref": "action-maps", "task": "Draw."},
         "inputs": {"geometry": "@1.read.report"}, "outputs": [["prepared", "structured-v1"]],
         "map_call": {"render_type": "azure_maps_openlayers", "areas": 1, "markers": 1, "paths": 1}},
        {"step_id": "summary", "capability_id": "compose", "arguments": {},
         "inputs": {"map": "draw.prepared"}, "outputs": [["answer", "markdown-v1"]]},
        {"step_id": "export", "capability_id": "render_file",
         "arguments": {"output_format": "csv", "file_name": "summary.csv"},
         "inputs": {"source": "summary.answer"}, "outputs": []},
    ]},
]


def _offered(turns=TURNS):
    runs, references = build_runs(turns, prefix="t")
    aliases = {shown.result_alias(item): item for item in references.values()}
    facts = services.describe_result_aliases(aliases, runs)
    return runs, references, aliases, facts


def test_an_earlier_output_is_named_with_its_maker_and_what_it_was_made_from():
    _runs, references, _aliases, facts = _offered()
    alias = shown.result_alias(references[(2, "draw", "prepared")])
    detail = facts["details"][alias]
    assert detail["made_by"] == {"action_ref": "action-maps"}
    assert detail["shown_outputs"] == ["map"]
    assert detail["made_from"] == [shown.result_alias(references[(1, "read", "report")])]
    rendered = facts["details"][shown.result_alias(references[(2, "summary", "answer")])]
    assert rendered["rendered_as"] == [{"output_format": "csv", "file_name": "summary.csv"}]
    # A result that is not an output carries none of the members.
    plain = facts["details"][shown.result_alias(references[(1, "read", "report")])]
    assert not {"made_by", "shown_outputs", "made_from", "rendered_as"} & set(plain)


def test_the_members_survive_compaction():
    _runs, references, _aliases, facts = _offered()
    alias = shown.result_alias(references[(2, "draw", "prepared")])
    detail = facts["details"][alias]
    compacted = services._bounded_result_details({alias: {**detail, "question": "x" * 40000}})[alias]
    assert compacted["details_not_listed"] is True
    for name in ("made_by", "shown_outputs", "made_from"):
        assert compacted[name] == detail[name]


def test_a_run_recorded_before_this_build_still_names_maker_and_lineage():
    runs, references = build_runs(TURNS, prefix="t")
    for run in runs:
        for record in run["execution_steps"]:
            record.pop("shown_outputs", None)
    aliases = {shown.result_alias(item): item for item in references.values()}
    detail = services.describe_result_aliases(aliases, runs)["details"][
        shown.result_alias(references[(2, "draw", "prepared")])
    ]
    assert detail["made_by"] == {"action_ref": "action-maps"} and "shown_outputs" not in detail
    assert detail["made_from"]


def test_the_run_ledger_names_the_output_the_result_that_holds_it_and_its_sources():
    runs, references, _aliases, _facts = _offered()
    entry = context_module.build_run_ledger(runs)["runs"][-1]
    maps = [item for item in entry["artifacts"] if item.get("kind") == "map"]
    assert maps == [{
        "kind": "map", "name": "",
        "result": shown.result_alias(references[(2, "draw", "prepared")]),
        "made_from": [shown.result_alias(references[(1, "read", "report")])],
    }]


# --- the plan rule ---------------------------------------------------------------------------

def _producers():
    _runs, references, aliases, facts = _offered()
    return references, schema.retained_result_producers(aliases, facts["details"])


def _plan(*steps):
    return {"steps": list(steps)}


def _bound_to(alias):
    return {"binding": {"existing_result": alias, "step_id": None, "output_name": None}}


def test_a_step_with_the_maker_of_an_earlier_output_and_no_input_is_refused():
    references, producers = _producers()
    with pytest.raises(schema.PlanValidationError) as error:
        schema.validate_earlier_output_bindings(_plan(_action("label")), producers)
    assert error.value.rule == "earlier_output_not_bound" and error.value.code == "plan_inputs_invalid"
    feedback = error.value.feedback
    map_alias = shown.result_alias(references[(2, "draw", "prepared")])
    assert feedback["made_by"] == {"action_ref": "action-maps"}
    assert feedback["earlier_outputs"] == [{
        "alias": map_alias, "shown_outputs": ["map"],
        "made_from": [shown.result_alias(references[(1, "read", "report")])],
    }]
    assert feedback["the_step_reads"] == []


@pytest.mark.parametrize("bound", [(2, "draw", "prepared"), (1, "read", "report")])
def test_the_output_or_a_result_it_was_made_from_is_admitted(bound):
    references, producers = _producers()
    step = _action("label", inputs={"earlier": _bound_to(shown.result_alias(references[bound]))})
    schema.validate_earlier_output_bindings(_plan(step), producers)


def test_an_output_read_through_a_plan_step_is_admitted():
    references, producers = _producers()
    prepare = {
        "step_id": "prepare", "capability_id": "compose", "enabled": True, "arguments": {},
        "inputs": {"map": _bound_to(shown.result_alias(references[(2, "draw", "prepared")]))},
    }
    step = _action("label", inputs={"prepared": {"binding": {"step_id": "prepare", "output_name": "answer"}}})
    schema.validate_earlier_output_bindings(_plan(prepare, step), producers)


def test_an_unrelated_earlier_result_does_not_satisfy_the_rule():
    references, producers = _producers()
    step = _action("label", inputs={"answer": _bound_to(shown.result_alias(references[(2, "summary", "answer")]))})
    with pytest.raises(schema.PlanValidationError) as error:
        schema.validate_earlier_output_bindings(_plan(step), producers)
    assert error.value.feedback["the_step_reads"] == [shown.result_alias(references[(2, "summary", "answer")])]


def test_another_maker_an_image_a_file_and_a_disabled_step_are_not_held():
    _references, producers = _producers()
    other = _action("other", action_ref="action-mail")
    image = {"step_id": "picture", "capability_id": "generate_image", "enabled": True, "arguments": {}, "inputs": {}}
    export = {
        "step_id": "export", "capability_id": "render_file", "enabled": True,
        "arguments": {"output_format": "csv"}, "inputs": {},
    }
    disabled = {**_action("off"), "enabled": False}
    schema.validate_earlier_output_bindings(_plan(other, image, export, disabled), producers)


def test_no_offered_output_means_no_rule():
    schema.validate_earlier_output_bindings(_plan(_action("label")), {})
    # Producers described before 1.0.230 have no maker, so nothing is held to them.
    old = {"saved_x": {"capability_id": "action_invoke", "output_name": "prepared", "complete": True}}
    schema.validate_earlier_output_bindings(_plan(_action("label")), old)


def test_an_earlier_result_of_the_same_maker_that_showed_nothing_is_not_an_output():
    """A document read by the same action is a result, not an output a later turn changes.

    Found by the stored-chunk format test: each turn read a document with the same action,
    and the rule refused every turn after the first.
    """
    _references, producers = _producers()
    unshown = {
        alias: {**facts, "shown_outputs": []} for alias, facts in producers.items()
    }
    schema.validate_earlier_output_bindings(_plan(_action("label")), unshown)
    old_run = {
        alias: {name: value for name, value in facts.items() if name != "shown_outputs"}
        for alias, facts in producers.items()
    }
    schema.validate_earlier_output_bindings(_plan(_action("label")), old_run)


def test_the_rule_runs_inside_the_plan_requirements():
    _references, producers = _producers()
    plan = {"steps": [{**_action("label"), "role": "gather", "outputs": []}]}
    with pytest.raises(schema.PlanValidationError) as error:
        schema.validate_plan_requirements(plan, {}, result_producers=producers)
    assert error.value.rule == "earlier_output_not_bound"
